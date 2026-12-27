"""Transactional whole-disk Partclone/RAW bundle capture."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from typing import Callable, Mapping

from .artifact_writer import ArtifactWriteError, write_artifact
from .capture import CaptureCancelled, CaptureError, capture_partition
from .disk_bundle_plan import DiskBundlePlanError, plan_whole_disk_bundle
from .image_manifest import ImageManifest, ManifestValidationError, PartitionLayoutEntry
from .image_publication import ImagePublicationError, publish_image_set
from .image_security import (ImageSecurityError, encrypt_artifact_with_passphrase,
                             preflight_image_security)
from .privilege import PrivilegeError, privileged_argv
from .raw_range_capture import RawRangeCaptureError, capture_raw_disk_range
from .sfdisk_layout import parse_sfdisk_dump
from .source_safety import SourceSafetyError, check_capture_source_safe


class DiskBundleCaptureError(RuntimeError):
    """A whole-disk bundle could not be safely captured and committed."""


def _run(runner, command):
    try:
        return runner(command, check=True, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DiskBundleCaptureError(f"metadata command failed ({command[0]}): {exc}") from exc


def _walk_lsblk(nodes):
    for node in nodes:
        if isinstance(node, dict):
            yield node
            yield from _walk_lsblk(node.get("children") or [])


def capture_disk_bundle(
    source_path: str,
    image_id: str,
    repository: str | os.PathLike[str],
    *,
    compression: str = "none",
    compression_level: int | None = None,
    executables: Mapping[str, str | None] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    device_validator: Callable[[str], bool] | None = None,
    popen_factory: Callable[..., subprocess.Popen] | None = None,
    source_safety_check: Callable[[str], None] | None = None,
    effective_uid: Callable[[], int] | None = None,
    progress_callback: Callable[[int, int | None], None] | None = None,
    age_passphrase: str | None = None,
) -> ImageManifest:
    """Capture each partition with Partclone where possible and RAW otherwise.

    Unallocated ranges and disk regions outside partitions are stored as exact
    byte-range RAW boot-area artifacts. The manifest is the final publication
    marker; no partial set is made visible in the repository.
    """
    if not isinstance(image_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id):
        raise DiskBundleCaptureError("image_id must be a safe identifier")
    available = dict(executables or {})
    try:
        if age_passphrase is not None:
            preflight_image_security(age_executable=available.get("age"), age_passphrase=age_passphrase)
    except ImageSecurityError as exc:
        raise DiskBundleCaptureError(f"image security preflight failed: {exc}") from exc
    run = runner or subprocess.run
    validator = device_validator
    if validator is None:
        from .capture import _is_block_device
        validator = _is_block_device
    if not validator(source_path):
        raise DiskBundleCaptureError(f"source is not an accessible block device: {source_path}")
    initial_rdev = os.stat(source_path).st_rdev if device_validator is None else None
    safety = source_safety_check or check_capture_source_safe
    try:
        safety(source_path)
    except SourceSafetyError as exc:
        raise DiskBundleCaptureError(f"unsafe capture source: {exc}") from exc

    repo = os.path.abspath(os.fspath(repository))
    try:
        repo_info = os.lstat(repo)
    except OSError as exc:
        raise DiskBundleCaptureError("image repository is unavailable") from exc
    if not stat.S_ISDIR(repo_info.st_mode):
        raise DiskBundleCaptureError("image repository must be a real directory")

    lsblk = available.get("lsblk") or shutil.which("lsblk")
    sfdisk = available.get("sfdisk") or shutil.which("sfdisk")
    dd = available.get("dd") or shutil.which("dd")
    if not lsblk or not sfdisk or not dd:
        raise DiskBundleCaptureError("lsblk, sfdisk and dd are required for disk bundle capture")

    geometry_result = _run(run, [lsblk, "--bytes", "--json", "--nodeps", "--output",
                                 "SIZE,LOG-SEC,PTTYPE", source_path])
    try:
        geometry_data = json.loads(geometry_result.stdout)
        disk_nodes = geometry_data["blockdevices"]
        if len(disk_nodes) != 1:
            raise ValueError("expected exactly one disk")
        disk_node = disk_nodes[0]
        source_size = int(disk_node["size"])
        sector_size = int(disk_node["log-sec"])
        pttype = (disk_node.get("pttype") or "").lower()
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        raise DiskBundleCaptureError("lsblk returned invalid disk geometry") from exc
    table_type = {"gpt": "gpt", "dos": "mbr", "mbr": "mbr"}.get(pttype, "unknown")
    if source_size <= 0 or sector_size not in {512, 4096} or source_size % sector_size:
        raise DiskBundleCaptureError("disk geometry is invalid or unsupported")

    def capture_full_raw_fallback() -> ImageManifest:
        # A complete RAW disk image is the final fallback when no usable
        # partition bundle can be produced. Reuse the existing transactional
        # disk capture engine and its manifest/encryption/publication contract.
        from .disk_capture import DiskCaptureError, capture_disk
        try:
            return capture_disk(
                source_path, image_id, repo, compression=compression,
                compression_level=compression_level, executables=available,
                device_validator=device_validator, runner=run,
                popen_factory=popen_factory, source_safety_check=safety,
                effective_uid=effective_uid, progress_callback=progress_callback,
                age_passphrase=age_passphrase,
            )
        except DiskCaptureError as exc:
            raise DiskBundleCaptureError(f"complete RAW disk fallback failed: {exc}") from exc

    if not pttype:
        return capture_full_raw_fallback()

    try:
        command = privileged_argv([sfdisk, "--dump", source_path], effective_uid=effective_uid)
    except PrivilegeError as exc:
        raise DiskBundleCaptureError(f"cannot obtain privileges for partition metadata: {exc}") from exc
    table_text = _run(run, command).stdout
    try:
        parsed = parse_sfdisk_dump(table_text)
    except ManifestValidationError as exc:
        raise DiskBundleCaptureError(f"invalid partition layout: {exc}") from exc
    if not parsed:
        return capture_full_raw_fallback()

    tree_result = _run(run, [lsblk, "--bytes", "--json", "--paths", "--output",
                             "NAME,TYPE,PARTN,FSTYPE,PARTTYPE,PARTUUID,LABEL", source_path])
    try:
        tree = json.loads(tree_result.stdout)["blockdevices"]
        nodes = list(_walk_lsblk(tree))
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        raise DiskBundleCaptureError("lsblk returned invalid partition inventory") from exc
    by_number = {}
    for node in nodes:
        if node.get("type") == "part" and node.get("partn") is not None:
            number = int(node["partn"])
            if number in by_number:
                raise DiskBundleCaptureError(f"lsblk reported duplicate partition number {number}")
            by_number[number] = node
    if set(by_number) != {entry.number for entry in parsed}:
        raise DiskBundleCaptureError("lsblk partition devices do not match the sfdisk layout")

    filesystems = {}
    partitions = []
    for entry in parsed:
        node = by_number[entry.number]
        fs = node.get("fstype")
        fs = fs.lower() if isinstance(fs, str) and fs.strip() else None
        filesystems[entry.number] = fs
        partitions.append(PartitionLayoutEntry(
            number=entry.number, start_lba=entry.start_lba, size_lba=entry.size_lba,
            type=entry.type, unique_id=node.get("partuuid") or entry.unique_id,
            name=node.get("label") or entry.name, flags=entry.flags, filesystem=fs,
        ))

    partclone_paths = {}
    partclone_executables = {}
    for fs in {value for value in filesystems.values() if value}:
        executable_name = {
            "btrfs": "partclone.btrfs", "ext2": "partclone.extfs",
            "ext3": "partclone.extfs", "ext4": "partclone.ext4",
            "exfat": "partclone.exfat", "fat": "partclone.fat",
            "fat12": "partclone.fat", "fat16": "partclone.fat",
            "fat32": "partclone.fat", "vfat": "partclone.fat",
            "f2fs": "partclone.f2fs", "ntfs": "partclone.ntfs",
            "ntfs3": "partclone.ntfs", "xfs": "partclone.xfs",
        }.get(fs)
        if executable_name:
            path = available.get(executable_name) or shutil.which(executable_name)
            if path:
                partclone_paths[fs] = path
                partclone_executables[executable_name] = path
    capture_executables = dict(available)
    capture_executables.update(partclone_executables)
    capture_executables["dd"] = dd
    try:
        plan = plan_whole_disk_bundle(source_size, sector_size, partitions, filesystems, partclone_paths)
    except DiskBundlePlanError:
        return capture_full_raw_fallback()

    age = available.get("age") or shutil.which("age")
    def protect(artifact):
        if age_passphrase is not None:
            return encrypt_artifact_with_passphrase(
                os.path.join(stage, artifact.filename), artifact, age_passphrase,
                age_executable=age,
            )
        return artifact

    stage = tempfile.mkdtemp(prefix=".feclora-disk-bundle-", dir=repo)
    manifest_name = image_id + ".manifest.json"
    table_name = image_id + ".sfdisk"
    artifacts = []
    names = []
    try:
        table_artifact = write_artifact(
            stage, table_name, __import__("io").BytesIO(table_text.encode("utf-8")),
            role="partition-table", image_format="raw",
        )
        # Keep the small partition-table metadata plaintext so layout preview
        # can verify the bundle without requiring a decryption identity.
        artifacts.append(table_artifact)
        names.append(table_artifact.filename)

        total = len(plan)
        for index, segment in enumerate(plan):
            if initial_rdev is not None and os.stat(source_path).st_rdev != initial_rdev:
                raise DiskBundleCaptureError("source block-device identity changed during capture")
            if segment.kind == "raw-range":
                filename = f"{image_id}.range-{index:04d}.raw"
                artifact = capture_raw_disk_range(
                    source_path, segment.start_bytes, segment.length_bytes, stage, filename,
                    executables=capture_executables, device_validator=validator,
                    popen_factory=popen_factory, source_safety_check=safety,
                    effective_uid=effective_uid,
                    progress_callback=progress_callback,
                    compression=compression, compression_level=compression_level,
                )
            else:
                number = segment.partition_number
                node = by_number[number]
                part_path = node.get("name")
                if not isinstance(part_path, str) or not part_path.startswith("/dev/"):
                    raise DiskBundleCaptureError(f"partition {number} has no safe device path")
                filename = f"{image_id}.p{number}.img"
                try:
                    artifact = capture_partition(
                        part_path, segment.filesystem, stage, filename, f"p{number}",
                        capture_executables, compression=compression,
                        compression_level=compression_level,
                        device_validator=device_validator, popen_factory=popen_factory,
                        source_safety_check=safety,
                        expected_size_bytes=segment.length_lba * sector_size,
                        effective_uid=effective_uid,
                        progress_callback=progress_callback,
                    )
                except CaptureCancelled:
                    raise
                except CaptureError as partclone_error:
                    # If Partclone cannot complete a supported partition, retry
                    # that partition as RAW before abandoning the whole bundle.
                    raw_suffix = {
                        "none": "", "gzip": ".gz", "xz": ".xz",
                        "zstd": ".zst", "lz4": ".lz4",
                    }[compression]
                    raw_filename = f"{image_id}.p{number}.raw{raw_suffix}"
                    try:
                        artifact = capture_partition(
                            part_path, None, stage, raw_filename, f"p{number}",
                            capture_executables, compression=compression,
                            compression_level=compression_level,
                            device_validator=device_validator, popen_factory=popen_factory,
                            source_safety_check=safety,
                            expected_size_bytes=segment.length_bytes,
                            effective_uid=effective_uid,
                            progress_callback=progress_callback,
                        )
                    except CaptureCancelled:
                        raise
                    except CaptureError as raw_error:
                        raise DiskBundleCaptureError(
                            f"partition {number} Partclone capture failed and RAW fallback failed: {raw_error}"
                        ) from partclone_error
            artifact = protect(artifact)
            artifacts.append(artifact)
            names.append(artifact.filename)

        manifest = ImageManifest.from_dict({
            "schema_version": 1, "image_id": image_id, "image_type": "disk",
            "source_size_bytes": source_size, "logical_sector_size": sector_size,
            "partition_table": table_type, "partitions": [item.to_dict() for item in partitions],
            "artifacts": [item.to_dict() for item in artifacts],
        })
        manifest_path = os.path.join(stage, manifest_name)
        fd = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(manifest.to_json())
            output.flush()
            os.fsync(output.fileno())
        names.append(manifest_name)
        try:
            publish_image_set(repo, stage, names)
        except (FileExistsError, ImagePublicationError) as exc:
            raise DiskBundleCaptureError(f"cannot publish disk bundle: {exc}") from exc
        return manifest
    except (OSError, ArtifactWriteError, ImageSecurityError, ManifestValidationError, RawRangeCaptureError) as exc:
        raise DiskBundleCaptureError(f"disk bundle capture failed: {exc}") from exc
    finally:
        shutil.rmtree(stage, ignore_errors=True)
