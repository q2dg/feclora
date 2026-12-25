"""Verified whole-disk restore using generic dd and standard decompressors."""
from __future__ import annotations
import gzip
import hashlib
import lzma
import os
import shutil
import stat
import subprocess
import tempfile
from .process_control import stop_process
import zlib
from contextlib import contextmanager
from typing import Any, Callable
from .image_manifest import ImageArtifact, ImageManifest, ManifestValidationError
from .image_security import (ImageSecurityError, decrypt_artifact_stream_to_temp,
                             decrypt_artifact_stream_with_passphrase_to_temp)
from .source_safety import SourceSafetyError, check_capture_source_safe
from .privilege import PrivilegeError, privileged_argv
from .compression import CompressionError, ExternalDecompressionStream

class DiskRestoreError(RuntimeError):
    """A whole-disk restore was rejected or failed."""


class DiskRestoreCancelled(DiskRestoreError):
    """The operator cancelled a running whole-disk restore."""

def _open_artifact(repository: str, artifact: ImageArtifact):
    path = os.path.join(repository, artifact.filename)
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            raise DiskRestoreError("image artifact must be a regular file")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise DiskRestoreError(f"cannot safely open image artifact: {exc}") from exc
    stream = os.fdopen(fd, "rb")
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise DiskRestoreError("image artifact changed type while opening")
    return stream

def _verify_stored_artifact(stream: Any, artifact: ImageArtifact) -> None:
    digest = hashlib.sha256()
    size = 0
    while True:
        chunk = stream.read(1024 * 1024)
        if not chunk:
            break
        size += len(chunk)
        digest.update(chunk)
    if size != artifact.size_bytes:
        raise DiskRestoreError("stored artifact size does not match manifest")
    if digest.hexdigest() != artifact.sha256:
        raise DiskRestoreError("artifact SHA-256 does not match manifest")
    stream.seek(0)


@contextmanager
def _verified_artifact_stream(repository: str, artifact: ImageArtifact,
                              age_identity_file: str | os.PathLike[str] | None,
                              age_executable: str | None, age_passphrase: str | None = None):
    with _open_artifact(repository, artifact) as stored:
        _verify_stored_artifact(stored, artifact)
        if artifact.encryption == "none":
            yield stored
            return
        if artifact.encryption != "age":
            raise DiskRestoreError("unsupported image encryption")
        if age_identity_file is not None and age_passphrase is not None:
            raise DiskRestoreError("choose either an age identity file or a symmetric passphrase, not both")
        try:
            # The source repository may be a read-only remote mount. Keep
            # authenticated plaintext in the local temporary filesystem instead.
            if age_passphrase is not None:
                staged = decrypt_artifact_stream_with_passphrase_to_temp(
                    stored, age_passphrase, tempfile.gettempdir(),
                    age_executable=age_executable,
                )
            elif age_identity_file:
                staged = decrypt_artifact_stream_to_temp(
                    stored, age_identity_file,
                    tempfile.gettempdir(), age_executable=age_executable,
                )
            else:
                raise DiskRestoreError("this image is age-encrypted; an identity file or symmetric passphrase is required")
        except ImageSecurityError as exc:
            raise DiskRestoreError(f"image decryption/authentication failed: {exc}") from exc
        try:
            with open(staged, "rb") as plaintext:
                yield plaintext
        finally:
            try:
                os.unlink(staged)
            except FileNotFoundError:
                pass
            parent = os.path.dirname(staged)
            if os.path.basename(parent).startswith(".feclora-age-"):
                try:
                    os.rmdir(parent)
                except OSError:
                    pass

def _decoded_stream(stream: Any, compression: str, executables: dict[str, str | None] | None = None):
    if compression == "none":
        return stream
    if compression == "gzip":
        return gzip.GzipFile(fileobj=stream, mode="rb")
    if compression == "xz":
        return lzma.LZMAFile(stream, mode="rb")
    if compression in {"zstd", "lz4"}:
        try:
            return ExternalDecompressionStream(stream, compression, executables)
        except CompressionError as exc:
            raise DiskRestoreError(str(exc)) from exc
    raise DiskRestoreError("unsupported restore compression")

def _preflight_decoded_size(stream: Any, artifact: ImageArtifact, expected: int, executables: dict[str, str | None] | None = None) -> None:
    decoded = _decoded_stream(stream, artifact.compression, executables)
    total = 0
    try:
        while True:
            chunk = decoded.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > expected:
                raise DiskRestoreError("decoded image exceeds manifest source size")
        if hasattr(decoded, "finish"):
            decoded.finish()
    except (OSError, EOFError, lzma.LZMAError, zlib.error, CompressionError) as exc:
        raise DiskRestoreError(f"image decompression preflight failed: {exc}") from exc
    finally:
        if decoded is not stream:
            decoded.close()
    if total != expected:
        raise DiskRestoreError("decoded image size does not match manifest source size")
    stream.seek(0)

def _target_geometry(target_path: str, lsblk: str, runner: Callable[..., Any]) -> tuple[int, int]:
    try:
        result = runner(
            [lsblk, "--bytes", "--noheadings", "--nodeps", "--output", "SIZE,TYPE,LOG-SEC,RO", target_path],
            check=True, capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DiskRestoreError(f"cannot inspect target disk: {exc}") from exc
    fields = result.stdout.split()
    if len(fields) != 4 or fields[1] != "disk":
        raise DiskRestoreError("restore target must be exactly one whole disk")
    try:
        size, sector_size = int(fields[0]), int(fields[2])
        read_only = fields[3] == "1"
    except ValueError as exc:
        raise DiskRestoreError("lsblk returned invalid target capacity") from exc
    if size <= 0 or sector_size not in {512, 4096} or read_only:
        raise DiskRestoreError("target disk geometry is invalid or read-only")
    return size, sector_size

def _restore_qcow2_disk(
    manifest: ImageManifest,
    repository: str,
    target_path: str,
    *,
    confirmation: str,
    initial_device_number: int | None,
    executables: dict[str, str | None] | None,
    device_validator: Callable[[str], bool] | None,
    runner: Callable[..., Any] | None,
    popen_factory: Callable[..., Any] | None,
    target_safety_check: Callable[[str], None] | None,
    effective_uid: Callable[[], int] | None,
    progress_callback: Callable[[int, int], None] | None,
    age_identity_file: str | os.PathLike[str] | None,
    age_passphrase: str | None,
    pre_write_callback: Callable[[], None] | None,
) -> ImageManifest:
    """Convert a verified QCOW2 artifact to a private RAW staging image, then use the normal restore path."""
    import json
    available = executables or {}
    qemu_img = available.get("qemu-img") or shutil.which("qemu-img")
    if not qemu_img:
        raise DiskRestoreError("qemu-img is required to restore a QCOW2 disk image")
    artifacts = [item for item in manifest.artifacts if item.role == "disk-image"]
    if len(artifacts) != 1 or artifacts[0].format != "qcow2":
        raise DiskRestoreError("QCOW2 restore requires exactly one QCOW2 disk-image artifact")
    artifact = artifacts[0]
    if artifact.compression != "none" or artifact.encryption != "none":
        raise DiskRestoreError("QCOW2 disk artifacts cannot use separate compression or age encryption")
    if age_passphrase is not None:
        raise DiskRestoreError("QCOW2 disk artifacts do not accept an age passphrase")
    run = runner or subprocess.run
    with tempfile.TemporaryDirectory(prefix="feclora-qcow2-restore-") as temporary:
        required_bytes = artifact.size_bytes + manifest.source_size_bytes + 64 * 1024 * 1024
        try:
            available_bytes = shutil.disk_usage(temporary).free
        except OSError as exc:
            raise DiskRestoreError(f"cannot check QCOW2 restore staging capacity: {exc}") from exc
        if available_bytes < required_bytes:
            raise DiskRestoreError(
                f"insufficient QCOW2 restore staging space: need {required_bytes} bytes, have {available_bytes}"
            )
        staged_source = os.path.join(temporary, "source.qcow2")
        digest = hashlib.sha256()
        copied = 0
        with _open_artifact(repository, artifact) as source, open(staged_source, "xb") as destination:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                destination.write(chunk)
                digest.update(chunk)
                copied += len(chunk)
            destination.flush()
            os.fsync(destination.fileno())
        if copied != artifact.size_bytes or digest.hexdigest() != artifact.sha256:
            raise DiskRestoreError("stored QCOW2 artifact size or SHA-256 does not match manifest")

        def qemu(argv: list[str]) -> Any:
            try:
                result = run(
                    argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                    check=False, timeout=24 * 60 * 60,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise DiskRestoreError(f"could not execute qemu-img: {exc}") from exc
            if result.returncode != 0:
                detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
                raise DiskRestoreError("qemu-img failed" + (f": {detail[:512]}" if detail else ""))
            return result

        info_result = qemu([qemu_img, "info", "--output=json", staged_source])
        try:
            info = json.loads(info_result.stdout)
        except (TypeError, json.JSONDecodeError) as exc:
            raise DiskRestoreError("qemu-img returned invalid QCOW2 metadata") from exc
        format_specific = info.get("format-specific") if isinstance(info, dict) else None
        format_data = format_specific.get("data", {}) if isinstance(format_specific, dict) else {}
        external_data_file = info.get("data-file") if isinstance(info, dict) else None
        if isinstance(format_data, dict):
            external_data_file = external_data_file or format_data.get("data-file")
        if (not isinstance(info, dict) or info.get("format") != "qcow2"
                or isinstance(info.get("virtual-size"), bool)
                or not isinstance(info.get("virtual-size"), int)
                or info.get("virtual-size") != manifest.source_size_bytes
                or info.get("backing-filename") or info.get("full-backing-filename")
                or external_data_file or info.get("encrypted") is True
                or (isinstance(format_data, dict) and format_data.get("encrypted") is True)):
            raise DiskRestoreError("QCOW2 format, dependencies or virtual capacity disagree with the image manifest")
        qemu([qemu_img, "check", "-f", "qcow2", staged_source])
        raw_path = os.path.join(temporary, "disk.raw")
        qemu([qemu_img, "convert", "-p", "-f", "qcow2", "-O", "raw", staged_source, raw_path])
        try:
            raw_info = os.lstat(raw_path)
        except OSError as exc:
            raise DiskRestoreError(f"QCOW2 conversion did not create a RAW staging file: {exc}") from exc
        if not stat.S_ISREG(raw_info.st_mode) or stat.S_ISLNK(raw_info.st_mode) or raw_info.st_size != manifest.source_size_bytes:
            raise DiskRestoreError("QCOW2 conversion did not preserve the declared disk capacity")
        os.chmod(raw_path, 0o600)
        raw_artifact = dict(artifact.to_dict())
        raw_artifact.update({
            "filename": "disk.raw", "format": "raw", "compression": "none",
            "size_bytes": raw_info.st_size,
        })
        raw_digest = hashlib.sha256()
        with open(raw_path, "rb") as raw_stream:
            for chunk in iter(lambda: raw_stream.read(1024 * 1024), b""):
                raw_digest.update(chunk)
        raw_artifact["sha256"] = raw_digest.hexdigest()
        raw_manifest_value = manifest.to_dict()
        raw_manifest_value["artifacts"] = [
            raw_artifact if item.role == "disk-image" else item.to_dict()
            for item in manifest.artifacts
        ]
        raw_manifest = ImageManifest.from_dict(raw_manifest_value)
        try:
            if device_validator is not None and not device_validator(target_path):
                raise DiskRestoreError("target device is no longer valid after QCOW2 conversion")
            if initial_device_number is not None and os.stat(target_path).st_rdev != initial_device_number:
                raise DiskRestoreError("target block-device identity changed during QCOW2 conversion")
        except OSError as exc:
            raise DiskRestoreError(f"cannot revalidate target after QCOW2 conversion: {exc}") from exc
        raw_manifest_path = os.path.join(temporary, "image.manifest.json")
        with open(raw_manifest_path, "x", encoding="utf-8") as stream:
            stream.write(raw_manifest.to_json())
        restore_validator = device_validator
        if initial_device_number is not None:
            def restore_validator(path: str) -> bool:
                try:
                    info = os.stat(path)
                except OSError:
                    return False
                return stat.S_ISBLK(info.st_mode) and info.st_rdev == initial_device_number
        restore_disk(
            raw_manifest_path, temporary, target_path, confirmation=confirmation,
            executables=executables, device_validator=restore_validator, runner=runner,
            popen_factory=popen_factory, target_safety_check=target_safety_check,
            effective_uid=effective_uid, progress_callback=progress_callback,
            pre_write_callback=pre_write_callback,
        )
        return manifest



def _restore_disk_bundle(
    manifest: ImageManifest,
    repository: str,
    target_path: str,
    *,
    confirmation: str,
    initial_device_number: int | None,
    executables: dict[str, str | None] | None,
    device_validator: Callable[[str], bool] | None,
    runner: Callable[..., Any] | None,
    popen_factory: Callable[..., Any] | None,
    target_safety_check: Callable[[str], None] | None,
    effective_uid: Callable[[], int] | None,
    progress_callback: Callable[[int, int], None] | None,
    age_identity_file: str | os.PathLike[str] | None,
    age_passphrase: str | None,
    pre_write_callback: Callable[[], None] | None,
) -> ImageManifest:
    """Materialize a verified partition bundle as RAW before touching the target."""
    available = executables or {}
    lsblk = available.get("lsblk") or shutil.which("lsblk")
    if not lsblk:
        raise DiskRestoreError("lsblk is required for whole-disk bundle restore")
    target_size, target_sector_size = _target_geometry(target_path, lsblk, runner or subprocess.run)
    if target_sector_size != manifest.logical_sector_size:
        raise DiskRestoreError("target logical sector size differs from the bundle")
    if target_size < manifest.source_size_bytes:
        raise DiskRestoreError("target disk is smaller than the bundle source")
    safety = target_safety_check or check_capture_source_safe
    try:
        safety(target_path)
    except SourceSafetyError as exc:
        raise DiskRestoreError(f"unsafe bundle restore target: {exc}") from exc
    partclone_map = {
        "btrfs": "partclone.btrfs", "ext2": "partclone.extfs",
        "ext3": "partclone.extfs", "ext4": "partclone.ext4",
        "exfat": "partclone.exfat", "fat": "partclone.fat",
        "fat12": "partclone.fat", "fat16": "partclone.fat",
        "fat32": "partclone.fat", "vfat": "partclone.fat",
        "f2fs": "partclone.f2fs", "ntfs": "partclone.ntfs",
        "ntfs3": "partclone.ntfs", "xfs": "partclone.xfs",
    }
    partitions = {f"p{item.number}": item for item in manifest.partitions}
    partition_artifacts = {
        item.partition_id: item for item in manifest.artifacts
        if item.role == "partition-image"
    }
    ranges = [item for item in manifest.artifacts if item.role == "boot-area"]
    table_artifacts = [item for item in manifest.artifacts if item.role == "partition-table"]
    if len(table_artifacts) != 1:
        raise DiskRestoreError("partition bundle must contain exactly one partition-table artifact")
    if any(item.role not in {"partition-table", "partition-image", "boot-area"}
           for item in manifest.artifacts):
        raise DiskRestoreError("partition bundle contains an unsupported artifact role")
    if set(partition_artifacts) != set(partitions):
        raise DiskRestoreError("partition bundle payloads do not match the manifest layout")
    largest_partition = max(
        (item.size_lba * manifest.logical_sector_size for item in manifest.partitions),
        default=0,
    )
    partclone_staging = sum(
        partitions[partition_id].size_lba * manifest.logical_sector_size
        for partition_id, artifact in partition_artifacts.items()
        if artifact.format == "partclone"
    )
    with tempfile.TemporaryDirectory(prefix="feclora-bundle-restore-") as temporary:
        required = manifest.source_size_bytes + largest_partition + partclone_staging + 64 * 1024 * 1024
        try:
            available_bytes = shutil.disk_usage(temporary).free
        except OSError as exc:
            raise DiskRestoreError(f"cannot check bundle staging capacity: {exc}") from exc
        if available_bytes < required:
            raise DiskRestoreError(
                f"insufficient bundle staging space: need {required} bytes, have {available_bytes}"
            )
        table_copy_path = os.path.join(temporary, "partition-table.raw")
        table_digest = hashlib.sha256()
        table_size = 0
        with _verified_artifact_stream(
            repository, table_artifacts[0], age_identity_file, available.get("age"), age_passphrase,
        ) as table_stored:
            decoded_table = _decoded_stream(table_stored, table_artifacts[0].compression, available)
            try:
                with open(table_copy_path, "xb") as table_output:
                    while True:
                        chunk = decoded_table.read(1024 * 1024)
                        if not chunk:
                            break
                        table_size += len(chunk)
                        if table_size > 1024 * 1024:
                            raise DiskRestoreError("partition-table metadata exceeds its 1 MiB safety limit")
                        table_output.write(chunk)
                        table_digest.update(chunk)
                    if hasattr(decoded_table, "finish"):
                        decoded_table.finish()
                    table_output.flush()
                    os.fsync(table_output.fileno())
            finally:
                if decoded_table is not table_stored:
                    decoded_table.close()
        raw_path = os.path.join(temporary, "disk.raw")
        raw_fd = os.open(raw_path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        def write_at(offset: int, data: bytes) -> None:
            view = memoryview(data)
            position = offset
            while view:
                written = os.pwrite(raw_fd, view, position)
                if written <= 0:
                    raise DiskRestoreError("short write while materializing bundle data")
                position += written
                view = view[written:]
        try:
            os.ftruncate(raw_fd, manifest.source_size_bytes)
            for artifact in ranges:
                offset = artifact.source_offset_bytes
                length = artifact.source_length_bytes
                with _verified_artifact_stream(
                    repository, artifact, age_identity_file, available.get("age"), age_passphrase,
                ) as stored:
                    decoded = _decoded_stream(stored, artifact.compression, available)
                    written = 0
                    try:
                        while written < length:
                            chunk = decoded.read(min(1024 * 1024, length - written))
                            if not chunk:
                                break
                            write_at(offset + written, chunk)
                            written += len(chunk)
                        extra = decoded.read(1)
                        if written != length or extra:
                            raise DiskRestoreError("decoded RAW range length differs from its manifest range")
                        if hasattr(decoded, "finish"):
                            decoded.finish()
                    except (OSError, EOFError, lzma.LZMAError, zlib.error, CompressionError) as exc:
                        raise DiskRestoreError(f"RAW range decompression failed: {exc}") from exc
                    finally:
                        if decoded is not stored:
                            decoded.close()

            for partition_id, artifact in partition_artifacts.items():
                partition = partitions[partition_id]
                offset = partition.start_lba * manifest.logical_sector_size
                length = partition.size_lba * manifest.logical_sector_size
                with _verified_artifact_stream(
                    repository, artifact, age_identity_file, available.get("age"), age_passphrase,
                ) as stored:
                    decoded = _decoded_stream(stored, artifact.compression, available)
                    if artifact.format == "raw":
                        written = 0
                        try:
                            while written < length:
                                chunk = decoded.read(min(1024 * 1024, length - written))
                                if not chunk:
                                    break
                                write_at(offset + written, chunk)
                                written += len(chunk)
                            if written != length or decoded.read(1):
                                raise DiskRestoreError(
                                    f"RAW partition {partition_id} length differs from its declared geometry"
                                )
                            if hasattr(decoded, "finish"):
                                decoded.finish()
                        except (OSError, EOFError, lzma.LZMAError, zlib.error, CompressionError) as exc:
                            raise DiskRestoreError(f"partition {partition_id} decompression failed: {exc}") from exc
                        finally:
                            if decoded is not stored:
                                decoded.close()
                    elif artifact.format == "partclone":
                        partclone_name = partclone_map.get(artifact.filesystem or "")
                        executable = available.get(partclone_name) if partclone_name else None
                        executable = executable or (shutil.which(partclone_name) if partclone_name else None)
                        if not executable:
                            raise DiskRestoreError(
                                f"Partclone restore utility is unavailable for {artifact.filesystem!r}"
                            )
                        partclone_image = os.path.join(temporary, f"{partition_id}.partclone")
                        with open(partclone_image, "xb") as image_file:
                            decoded_size = 0
                            try:
                                while True:
                                    chunk = decoded.read(1024 * 1024)
                                    if not chunk:
                                        break
                                    decoded_size += len(chunk)
                                    if decoded_size > length + 64 * 1024 * 1024:
                                        raise DiskRestoreError(
                                            f"Partclone artifact {partition_id} exceeds its safe decoded-size limit"
                                        )
                                    image_file.write(chunk)
                                if decoded_size <= 0:
                                    raise DiskRestoreError(f"Partclone artifact {partition_id} is empty")
                                if hasattr(decoded, "finish"):
                                    decoded.finish()
                                image_file.flush()
                                os.fsync(image_file.fileno())
                            except (OSError, EOFError, lzma.LZMAError, zlib.error, CompressionError) as exc:
                                raise DiskRestoreError(
                                    f"Partclone artifact {partition_id} decompression failed: {exc}"
                                ) from exc
                            finally:
                                if decoded is not stored:
                                    decoded.close()
                        output_path = os.path.join(temporary, f"{partition_id}.raw")
                        stderr_file = tempfile.TemporaryFile(mode="w+b")
                        process = None
                        try:
                            argv = privileged_argv(
                                [executable, "-r", "--restore_raw_file", "-F", "-f", "1", "-s", partclone_image, "-o", output_path],
                                effective_uid=effective_uid,
                            )
                            process = (popen_factory or subprocess.Popen)(
                                argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=stderr_file, close_fds=True,
                            )
                            return_code = process.wait()
                            if return_code != 0:
                                stderr_file.seek(0, os.SEEK_END)
                                stderr_file.seek(max(0, stderr_file.tell() - 8192))
                                detail = stderr_file.read(8192).decode("utf-8", errors="replace").strip()
                                raise DiskRestoreError(
                                    f"Partclone restore failed for {partition_id} (status {return_code})"
                                    + (f": {detail}" if detail else "")
                                )
                        except (OSError, PrivilegeError, subprocess.SubprocessError) as exc:
                            stop_process(process)
                            raise DiskRestoreError(f"could not restore Partclone partition {partition_id}: {exc}") from exc
                        finally:
                            stop_process(process)
                            stderr_file.close()
                        try:
                            output_fd = os.open(
                                output_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                            )
                        except OSError as exc:
                            raise DiskRestoreError(
                                f"Partclone did not create a safely accessible {partition_id} output"
                            ) from exc
                        try:
                            output_info = os.fstat(output_fd)
                            if not stat.S_ISREG(output_info.st_mode) or output_info.st_size != length:
                                raise DiskRestoreError(
                                    f"Partclone output for {partition_id} does not match partition geometry"
                                )
                            with os.fdopen(output_fd, "rb") as restored:
                                output_fd = -1
                                copied = 0
                                while True:
                                    chunk = restored.read(1024 * 1024)
                                    if not chunk:
                                        break
                                    write_at(offset + copied, chunk)
                                    copied += len(chunk)
                        finally:
                            if output_fd >= 0:
                                os.close(output_fd)
                        if copied != length:
                            raise DiskRestoreError(f"short read while assembling partition {partition_id}")
                        os.unlink(output_path)
                        os.unlink(partclone_image)
                    else:
                        raise DiskRestoreError(f"unsupported partition artifact format: {artifact.format}")
            os.fsync(raw_fd)
        finally:
            os.close(raw_fd)

        digest = hashlib.sha256()
        with open(raw_path, "rb") as raw_stream:
            for chunk in iter(lambda: raw_stream.read(1024 * 1024), b""):
                digest.update(chunk)
        raw_info = os.stat(raw_path, follow_symlinks=False)
        raw_manifest = ImageManifest.from_dict({
            "schema_version": 1, "image_id": manifest.image_id, "image_type": "disk",
            "source_size_bytes": manifest.source_size_bytes,
            "logical_sector_size": manifest.logical_sector_size,
            "partition_table": manifest.partition_table,
            "artifacts": [
                {
                    "filename": "partition-table.raw", "role": "partition-table", "format": "raw",
                    "compression": "none", "size_bytes": table_size,
                    "sha256": table_digest.hexdigest(),
                },
                {
                    "filename": "disk.raw", "role": "disk-image", "format": "raw",
                    "compression": "none", "size_bytes": raw_info.st_size,
                    "sha256": digest.hexdigest(),
                },
            ],
        })
        raw_manifest_path = os.path.join(temporary, "image.manifest.json")
        with open(raw_manifest_path, "x", encoding="utf-8") as output:
            output.write(raw_manifest.to_json())
        restore_validator = device_validator
        if initial_device_number is not None:
            def restore_validator(path: str) -> bool:
                try:
                    info = os.stat(path)
                except OSError:
                    return False
                return stat.S_ISBLK(info.st_mode) and info.st_rdev == initial_device_number
        restore_disk(
            raw_manifest_path, temporary, target_path, confirmation=confirmation,
            executables=executables, device_validator=restore_validator, runner=runner,
            popen_factory=popen_factory, target_safety_check=target_safety_check,
            effective_uid=effective_uid, progress_callback=progress_callback,
            pre_write_callback=pre_write_callback,
        )
    return manifest


def restore_disk(
    manifest_path: str | os.PathLike[str],
    repository: str | os.PathLike[str],
    target_path: str,
    *,
    confirmation: str,
    executables: dict[str, str | None] | None = None,
    device_validator: Callable[[str], bool] | None = None,
    runner: Callable[..., Any] | None = None,
    popen_factory: Callable[..., Any] | None = None,
    target_safety_check: Callable[[str], None] | None = None,
    effective_uid: Callable[[], int] | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
    age_identity_file: str | os.PathLike[str] | None = None,
    age_passphrase: str | None = None,
    pre_write_callback: Callable[[], None] | None = None,
) -> ImageManifest:
    """Restore a verified RAW or QCOW2 whole-disk image to a whole-disk block device.

    confirmation must equal the exact phrase ERASE followed by target_path.
    """
    if not isinstance(target_path, str) or not target_path.startswith("/dev/"):
        raise DiskRestoreError("target must be an absolute /dev/ path")
    if confirmation != f"ERASE {target_path}":
        raise DiskRestoreError(f"explicit confirmation required: ERASE {target_path}")
    validator = device_validator or (lambda path: stat.S_ISBLK(os.stat(path).st_mode))
    try:
        if not validator(target_path):
            raise DiskRestoreError(f"target is not an accessible block device: {target_path}")
        initial_device_number = os.stat(target_path).st_rdev if device_validator is None else None
    except OSError as exc:
        raise DiskRestoreError(f"cannot inspect target device: {exc}") from exc

    repo = os.path.abspath(os.fspath(repository))
    try:
        repo_info = os.lstat(repo)
    except OSError as exc:
        raise DiskRestoreError("image repository is unavailable") from exc
    if not stat.S_ISDIR(repo_info.st_mode):
        raise DiskRestoreError("image repository must be a real directory, not a symlink")
    manifest_file = os.fspath(manifest_path)
    if not os.path.isabs(manifest_file):
        manifest_file = os.path.join(repo, manifest_file)
    try:
        fd = os.open(manifest_file, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise DiskRestoreError("manifest must be a regular file, not a symlink")
            manifest_bytes = source.read(1024 * 1024 + 1)
            if len(manifest_bytes) > 1024 * 1024:
                raise DiskRestoreError("manifest exceeds the 1 MiB size limit")
            manifest = ImageManifest.from_json(manifest_bytes.decode("utf-8"))
    except (OSError, UnicodeError, ManifestValidationError) as exc:
        raise DiskRestoreError(f"cannot load valid image manifest: {exc}") from exc

    if manifest.image_type != "disk":
        raise DiskRestoreError("whole-disk restore requires a disk image manifest")
    disk_artifacts = [item for item in manifest.artifacts if item.role == "disk-image"]
    if not disk_artifacts and manifest.partitions and any(
        item.role in {"partition-image", "boot-area"} for item in manifest.artifacts
    ):
        return _restore_disk_bundle(
            manifest, repo, target_path, confirmation=confirmation,
            initial_device_number=initial_device_number,
            executables=executables, device_validator=device_validator, runner=runner,
            popen_factory=popen_factory, target_safety_check=target_safety_check,
            effective_uid=effective_uid, progress_callback=progress_callback,
            age_identity_file=age_identity_file, age_passphrase=age_passphrase,
            pre_write_callback=pre_write_callback,
        )
    if len(disk_artifacts) != 1:
        raise DiskRestoreError("manifest must contain exactly one disk-image artifact")
    if disk_artifacts[0].format == "qcow2":
        return _restore_qcow2_disk(
            manifest, repo, target_path, confirmation=confirmation,
            initial_device_number=initial_device_number,
            executables=executables, device_validator=device_validator, runner=runner,
            popen_factory=popen_factory, target_safety_check=target_safety_check,
            effective_uid=effective_uid, progress_callback=progress_callback,
            age_identity_file=age_identity_file, age_passphrase=age_passphrase,
            pre_write_callback=pre_write_callback,
        )
    if disk_artifacts[0].format != "raw":
        raise DiskRestoreError("manifest disk-image artifact must use raw or qcow2 format")
    artifact = disk_artifacts[0]
    if artifact.compression not in {"none", "gzip", "xz", "zstd", "lz4"}:
        raise DiskRestoreError("unsupported restore compression")
    available = executables or {}
    dd = available.get("dd") or shutil.which("dd")
    lsblk = available.get("lsblk") or shutil.which("lsblk")
    if not dd or not lsblk:
        raise DiskRestoreError("dd and lsblk are required for whole-disk restore")
    run = runner or subprocess.run
    target_size, target_sector_size = _target_geometry(target_path, lsblk, run)
    if target_sector_size != manifest.logical_sector_size:
        raise DiskRestoreError("target logical sector size differs from the image")
    if target_size < manifest.source_size_bytes:
        raise DiskRestoreError("target disk is smaller than the source image")
    partition_table = str(manifest.partition_table or "").lower()
    sgdisk = available.get("sgdisk") or shutil.which("sgdisk")
    if target_size > manifest.source_size_bytes and partition_table == "gpt" and not sgdisk:
        raise DiskRestoreError("sgdisk is required to relocate the backup GPT header on a larger target")
    safety = target_safety_check or check_capture_source_safe
    try:
        safety(target_path)
    except SourceSafetyError as exc:
        raise DiskRestoreError(f"unsafe restore target: {exc}") from exc

    with _verified_artifact_stream(repo, artifact, age_identity_file, available.get("age"), age_passphrase) as image:
        _preflight_decoded_size(image, artifact, manifest.source_size_bytes, available)
        try:
            if not validator(target_path):
                raise DiskRestoreError("target device identity is no longer valid")
            safety(target_path)
        except SourceSafetyError as exc:
            raise DiskRestoreError(f"restore target became unsafe: {exc}") from exc

        decoded = _decoded_stream(image, artifact.compression, available)
        process = None
        stderr_file = tempfile.TemporaryFile(mode="w+b")
        written = 0
        raw_digest = hashlib.sha256()
        try:
            if initial_device_number is not None and os.stat(target_path).st_rdev != initial_device_number:
                raise DiskRestoreError("block-device identity changed before restore")
            if pre_write_callback is not None:
                # Call only after manifest, artifact, geometry and safety
                # preflight has completed, immediately before the first write.
                pre_write_callback()
                if not validator(target_path):
                    raise DiskRestoreError("target device disappeared after authorization")
                if initial_device_number is not None and os.stat(target_path).st_rdev != initial_device_number:
                    raise DiskRestoreError("target block-device identity changed after authorization")
                try:
                    safety(target_path)
                except SourceSafetyError as exc:
                    raise DiskRestoreError(f"restore target became unsafe after authorization: {exc}") from exc
            factory = popen_factory or subprocess.Popen
            try:
                command = privileged_argv([dd, f"of={target_path}", "bs=4M", "conv=fsync", "status=none"], effective_uid=effective_uid)
                process = factory(
                    command,
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                    stderr=stderr_file, close_fds=True,
                )
            except (OSError, PrivilegeError) as exc:
                raise DiskRestoreError(f"could not start dd: {exc}") from exc
            if process.stdin is None:
                raise DiskRestoreError("dd did not provide a writable input pipe")
            try:
                while True:
                    chunk = decoded.read(1024 * 1024)
                    if not chunk:
                        break
                    view = memoryview(chunk)
                    while view:
                        count = process.stdin.write(view)
                        if count is None or count <= 0:
                            raise DiskRestoreError("dd input pipe stopped accepting data")
                        raw_digest.update(view[:count])
                        written += count
                        view = view[count:]
                    if progress_callback is not None:
                        progress_callback(written, manifest.source_size_bytes)
                if hasattr(decoded, "finish"):
                    decoded.finish()
                process.stdin.close()
            except (BrokenPipeError, OSError, EOFError, lzma.LZMAError, zlib.error, CompressionError) as exc:
                stop_process(process)
                raise DiskRestoreError(f"failed while streaming image to dd: {exc}") from exc
            return_code = process.wait()
            if return_code != 0:
                stderr_file.seek(0)
                detail = stderr_file.read(8192).decode("utf-8", errors="replace").strip()
                raise DiskRestoreError(f"dd exited with status {return_code}" + (f": {detail}" if detail else ""))
            if written != manifest.source_size_bytes:
                raise DiskRestoreError("dd accepted a byte count different from manifest source size")

            # Read the destination back and compare the exact restored byte range.
            try:
                if not validator(target_path):
                    raise DiskRestoreError("target device identity changed before read-back verification")
                safety(target_path)
                if initial_device_number is not None and os.stat(target_path).st_rdev != initial_device_number:
                    raise DiskRestoreError("target block-device identity changed before read-back verification")
                verify_command = privileged_argv(
                    [dd, f"if={target_path}", "bs=4M", "iflag=count_bytes",
                     f"count={manifest.source_size_bytes}", "status=none"],
                    effective_uid=effective_uid,
                )
                verify_stderr = tempfile.TemporaryFile(mode="w+b")
                verify_process = None
                try:
                    verify_process = factory(
                        verify_command, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=verify_stderr, close_fds=True,
                    )
                    if verify_process.stdout is None:
                        raise DiskRestoreError("read-back dd did not provide an output pipe")
                    verify_digest = hashlib.sha256()
                    verify_size = 0
                    while True:
                        chunk = verify_process.stdout.read(1024 * 1024)
                        if not chunk:
                            break
                        verify_size += len(chunk)
                        verify_digest.update(chunk)
                    verify_process.stdout.close()
                    verify_return_code = verify_process.wait()
                    if verify_return_code != 0:
                        verify_stderr.seek(0)
                        detail = verify_stderr.read(8192).decode("utf-8", errors="replace").strip()
                        raise DiskRestoreError(
                            "read-back dd failed" + (f": {detail}" if detail else "")
                        )
                    if verify_size != manifest.source_size_bytes or verify_digest.digest() != raw_digest.digest():
                        raise DiskRestoreError("read-back verification failed: destination bytes differ from image")
                    if target_size > manifest.source_size_bytes and partition_table == "gpt":
                        try:
                            repair = privileged_argv([sgdisk, "-e", target_path], effective_uid=effective_uid)
                            run(repair, check=True, capture_output=True, text=True, timeout=60)
                            verify = privileged_argv([sgdisk, "-v", target_path], effective_uid=effective_uid)
                            run(verify, check=True, capture_output=True, text=True, timeout=60)
                        except (OSError, subprocess.SubprocessError, PrivilegeError) as exc:
                            raise DiskRestoreError(
                                f"image bytes were restored and read-back verified, but GPT relocation/verification failed: {exc}"
                            ) from exc
                finally:
                    stop_process(verify_process)
                    verify_stderr.close()
            except (OSError, PrivilegeError, SourceSafetyError) as exc:
                raise DiskRestoreError(f"read-back verification could not be completed: {exc}") from exc
        finally:
            stop_process(process)
            if decoded is not image:
                decoded.close()
            stderr_file.close()
    return manifest
