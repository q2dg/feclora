"""Create a manifest-backed partition image set from the generic capture engine."""
from __future__ import annotations
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from typing import Any, Callable, Mapping
from .capture import CaptureCancelled, CaptureError, capture_partition, _FILESYSTEM_TO_PARTCLONE
from .capture_plan import CapturePlanError, plan_storage_capture
from .image_manifest import ImageArtifact, ImageManifest, ManifestValidationError
from .image_publication import ImagePublicationError, publish_image_set
from .image_security import (
    ImageSecurityError, encrypt_artifact, encrypt_artifact_with_passphrase,
    preflight_image_security,
)
from .btrfs_inventory import BtrfsInventoryError, collect_btrfs_topology
from .p2v import P2VError, convert_block_device_to_qcow2

class PartitionImageCaptureError(RuntimeError):
    """A partition image set could not be safely committed."""

def capture_partition_image(
    source_path: str,
    image_id: str,
    partition_id: str,
    repository: str | os.PathLike[str],
    *,
    compression: str = "none",
    compression_level: int | None = None,
    image_format: str = "bundle",
    executables: Mapping[str, str | None] | None = None,
    runner: Callable[..., Any] | None = None,
    device_validator: Callable[[str], bool] | None = None,
    popen_factory: Callable[..., Any] | None = None,
    source_safety_check: Callable[[str], None] | None = None,
    effective_uid: Callable[[], int] | None = None,
    progress_callback: Callable[[int, int | None], None] | None = None,
    age_recipients_file: str | os.PathLike[str] | None = None,
    age_passphrase: str | None = None,
    inventory: Mapping[str, Any],
) -> ImageManifest:
    """Capture a partition and publish its data artifact and manifest marker."""
    if not isinstance(image_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id):
        raise PartitionImageCaptureError("image_id must be a safe filename-compatible identifier")
    if not isinstance(partition_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}", partition_id):
        raise PartitionImageCaptureError("partition_id must be a safe filename-compatible identifier")
    if image_format not in {"raw", "qcow2", "bundle"}:
        raise PartitionImageCaptureError("image_format must be raw, qcow2 or bundle")
    if image_format == "qcow2" and compression != "none":
        raise PartitionImageCaptureError("QCOW2 does not support separate compression")
    if age_recipients_file is not None and age_passphrase is not None:
        raise PartitionImageCaptureError("recipient encryption is incompatible with passphrase encryption")
    if age_passphrase is not None and (
        not isinstance(age_passphrase, str) or not age_passphrase
        or len(age_passphrase.encode("utf-8")) > 1024
        or any(char in age_passphrase for char in "\r\n\x00")
    ):
        raise PartitionImageCaptureError("age passphrase must be 1-1024 UTF-8 bytes without line breaks")
    repo = os.path.abspath(os.fspath(repository))
    try:
        if not stat.S_ISDIR(os.lstat(repo).st_mode):
            raise PartitionImageCaptureError("repository must be a real directory")
    except OSError as exc:
        raise PartitionImageCaptureError("repository directory is unavailable") from exc
    available = executables or {}
    try:
        preflight_image_security(
            age_recipients_file=age_recipients_file,
            age_executable=available.get("age"),
        )
    except ImageSecurityError as exc:
        raise PartitionImageCaptureError(f"image security preflight failed: {exc}") from exc
    lsblk = available.get("lsblk") or shutil.which("lsblk")
    if not lsblk:
        raise PartitionImageCaptureError("lsblk is required for partition metadata")
    run = runner or subprocess.run
    try:
        result = run(
            [lsblk, "--bytes", "--noheadings", "--nodeps", "--output",
             "SIZE,LOG-SEC,TYPE,FSTYPE", source_path],
            check=True, capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PartitionImageCaptureError(f"cannot inspect source partition: {exc}") from exc
    fields = result.stdout.split()
    if len(fields) < 3 or fields[2] != "part":
        raise PartitionImageCaptureError("source must be exactly one partition")
    try:
        size, sector = int(fields[0]), int(fields[1])
    except ValueError as exc:
        raise PartitionImageCaptureError("lsblk returned invalid partition geometry") from exc
    if size <= 0 or sector not in {512, 4096}:
        raise PartitionImageCaptureError("partition geometry is invalid or unsupported")
    filesystem = fields[3].lower() if len(fields) > 3 else None
    if filesystem in {"", "-"}:
        filesystem = None

    if filesystem == "btrfs":
        btrfs_executable = available.get("btrfs") or shutil.which("btrfs")
        if not btrfs_executable:
            raise PartitionImageCaptureError(
                "btrfs-progs is required to verify single-device Btrfs capture scope"
            )
        try:
            topology = collect_btrfs_topology(
                which=lambda name: btrfs_executable if name == "btrfs" else None,
                runner=run,
                effective_uid=effective_uid or os.geteuid,
            )
        except BtrfsInventoryError as exc:
            raise PartitionImageCaptureError(
                f"cannot verify Btrfs device membership safely: {exc}"
            ) from exc
        source_real = os.path.realpath(source_path)
        matches = [
            filesystem_info
            for filesystem_info in topology["filesystems"]
            if any(
                os.path.realpath(device["path"]) == source_real
                for device in filesystem_info["devices"]
            )
        ]
        if len(matches) != 1:
            raise PartitionImageCaptureError(
                "cannot uniquely identify the source in the Btrfs device scan"
            )
        if matches[0]["total_devices"] != 1:
            raise PartitionImageCaptureError(
                "multi-device Btrfs capture is not supported; capture the complete filesystem as a coordinated set"
            )

    storage_metadata = None
    if inventory is not None:
        try:
            capture_plan = plan_storage_capture(dict(inventory), source_path, "partition")
        except CapturePlanError as exc:
            raise PartitionImageCaptureError(f"storage-layer capture planning failed: {exc}") from exc
        if capture_plan.get("blockers"):
            raise PartitionImageCaptureError(
                "partition source has unresolved storage dependencies: "
                + "; ".join(capture_plan["blockers"])
            )
        storage_metadata = capture_plan.get("manifest_storage")

    if not isinstance(inventory, Mapping):
        raise PartitionImageCaptureError("partition capture requires a current storage inventory")
    safe_partition_id = partition_id.replace("+", "_")
    stem = f"{image_id}_{safe_partition_id}"
    suffix = {"none": "", "gzip": ".gz", "xz": ".xz", "zstd": ".zst", "lz4": ".lz4"}.get(compression)
    if suffix is None:
        raise PartitionImageCaptureError("compression must be none, gzip, xz, zstd or lz4")
    artifact_name = f"{stem}.qcow2" if image_format == "qcow2" else f"{stem}.img{suffix}"
    manifest_name = f"{image_id}.manifest.json"
    stage = tempfile.mkdtemp(prefix=".feclora-partition-set-", dir=repo)
    try:
        if image_format == "qcow2":
            converted = convert_block_device_to_qcow2(
                source_path, os.path.join(stage, artifact_name),
                qemu_img=available.get("qemu-img"), blockdev=available.get("blockdev"),
                runner=run, source_safety_check=source_safety_check,
            )
            if (converted["virtual_size_bytes"] != size
                    or converted["logical_sector_size"] != sector):
                raise PartitionImageCaptureError("partition geometry changed during QCOW2 capture")
            qcow2_path = os.path.join(stage, artifact_name)
            info = os.lstat(qcow2_path)
            digest = hashlib.sha256()
            with open(qcow2_path, "rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            artifact = ImageArtifact(
                filename=artifact_name, role="partition-image", format="qcow2",
                compression="none", size_bytes=info.st_size, sha256=digest.hexdigest(),
                partition_id=partition_id,
                filesystem=filesystem if filesystem in _FILESYSTEM_TO_PARTCLONE else None,
            )
        else:
            artifact = capture_partition(
                source_path, filesystem, stage, artifact_name, partition_id,
                available, compression=compression, compression_level=compression_level,
                device_validator=device_validator, popen_factory=popen_factory,
                source_safety_check=source_safety_check, expected_size_bytes=size,
                effective_uid=effective_uid, progress_callback=progress_callback,
                force_raw=image_format == "raw",
            )
        if age_passphrase is not None:
            artifact = encrypt_artifact_with_passphrase(
                os.path.join(stage, artifact_name), artifact, age_passphrase,
                age_executable=available.get("age"),
            )
            artifact_name = artifact.filename
        elif age_recipients_file is not None:
            artifact = encrypt_artifact(
                os.path.join(stage, artifact_name), artifact, age_recipients_file,
                age_executable=available.get("age"),
            )
            artifact_name = artifact.filename
        manifest = ImageManifest.from_dict({
            "schema_version": 1, "image_id": image_id, "image_type": "partition",
            "source_size_bytes": size, "logical_sector_size": sector,
            "partition_table": "none", "artifacts": [artifact.to_dict()],
            **({"storage": storage_metadata} if storage_metadata is not None else {}),
        })
        manifest_stage = os.path.join(stage, manifest_name)
        fd = os.open(manifest_stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(manifest.to_json())
            output.flush()
            os.fsync(output.fileno())
        publish_names = [artifact_name, manifest_name]
        try:
            publish_image_set(repo, stage, publish_names)
        except FileExistsError as exc:
            raise PartitionImageCaptureError("image artifact already exists") from exc
        except ImagePublicationError as exc:
            raise PartitionImageCaptureError(str(exc)) from exc
        return manifest
    except CaptureCancelled:
        raise
    except (CaptureError, P2VError, ImageSecurityError, ManifestValidationError, OSError) as exc:
        raise PartitionImageCaptureError(f"partition image capture failed: {exc}") from exc
    finally:
        shutil.rmtree(stage, ignore_errors=True)
