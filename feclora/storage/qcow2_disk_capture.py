"""Manifest-backed whole-disk capture using QCOW2 as the disk-image format."""
from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from feclora.storage.artifact_writer import write_artifact
from feclora.storage.disk_capture import _parse_lsblk_geometry, _run_metadata
from feclora.storage.image_manifest import ImageArtifact, ImageManifest
from feclora.storage.sfdisk_layout import parse_sfdisk_dump
from feclora.storage.image_publication import publish_image_set
from feclora.storage.image_security import ImageSecurityError
from feclora.storage.qcow2_conversion import QCOW2ConversionError, create_qcow2_disk_image
from feclora.storage.privilege import PrivilegeError, privileged_argv


class QCOW2CaptureError(RuntimeError):
    """A QCOW2 whole-disk image could not be captured safely."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def capture_qcow2_disk(
    source_path: str,
    image_id: str,
    repository: str | os.PathLike[str],
    *,
    age_recipients_file: str | os.PathLike[str] | None = None,
    age_passphrase: str | None = None,
    runner=subprocess.run,
) -> ImageManifest:
    """Capture an offline physical disk as a normal Feclora QCOW2 image set."""
    if not isinstance(image_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id):
        raise QCOW2CaptureError("image_id must be a simple safe identifier")
    repo = Path(repository)
    try:
        repo_info = os.lstat(repo)
    except OSError as exc:
        raise QCOW2CaptureError("image repository is unavailable") from exc
    if not stat.S_ISDIR(repo_info.st_mode) or stat.S_ISLNK(repo_info.st_mode):
        raise QCOW2CaptureError("image repository must be a real directory")
    names = [f"{image_id}.disk.qcow2", f"{image_id}.sfdisk", f"{image_id}.manifest.json"]
    if any(os.path.lexists(repo / name) for name in names):
        raise QCOW2CaptureError("image identifier already exists in the selected repository")

    if age_recipients_file is not None and age_passphrase is not None:
        raise QCOW2CaptureError("choose either age recipients or a symmetric passphrase")
    if age_passphrase is not None and (not isinstance(age_passphrase, str) or not age_passphrase):
        raise QCOW2CaptureError("age passphrase must be a non-empty string")
    if age_recipients_file is not None or age_passphrase is not None:
        from feclora.storage.image_security import preflight_image_security
        try:
            if age_recipients_file is not None:
                preflight_image_security(age_recipients_file=age_recipients_file)
            elif not shutil.which("age"):
                raise ImageSecurityError("age executable is required for passphrase encryption")
        except ImageSecurityError as exc:
            raise QCOW2CaptureError(f"image security preflight failed: {exc}") from exc
    stage = Path(tempfile.mkdtemp(prefix=".feclora-qcow2-", dir=repo))
    os.chmod(stage, 0o700)
    try:
        converted = create_qcow2_disk_image(source_path, stage / names[0], runner=runner)
        lsblk = shutil.which("lsblk")
        sfdisk = shutil.which("sfdisk")
        if not lsblk or not sfdisk:
            raise QCOW2CaptureError("lsblk and sfdisk are required for QCOW2 disk metadata")
        geometry = _run_metadata(
            [lsblk, "--bytes", "--noheadings", "--nodeps", "--output", "SIZE,LOG-SEC,PTTYPE", source_path],
            runner,
        )
        source_size, sector_size, table_type = _parse_lsblk_geometry(geometry)
        if (source_size != converted["virtual_size_bytes"]
                or sector_size != converted["logical_sector_size"]):
            raise QCOW2CaptureError("source disk geometry changed during QCOW2 capture")
        if table_type == "none":
            table_text = "# No partition table reported by lsblk; QCOW2 preserves all sectors.\\n"
        else:
            try:
                command = privileged_argv([sfdisk, "--dump", source_path])
            except PrivilegeError as exc:
                raise QCOW2CaptureError(f"cannot obtain root privileges for sfdisk: {exc}") from exc
            table_text = _run_metadata(command, runner)
            if not table_text.strip():
                raise QCOW2CaptureError("sfdisk returned an empty partition table")
        partitions = parse_sfdisk_dump(table_text)
        disk_path = stage / names[0]
        disk_info = os.lstat(disk_path)
        disk_artifact = ImageArtifact(
            filename=names[0], role="disk-image", format="qcow2", compression="none",
            size_bytes=disk_info.st_size, sha256=_sha256(disk_path),
        )
        table_artifact = write_artifact(
            stage, names[1], io.BytesIO(table_text.encode("utf-8")),
            role="partition-table", image_format="raw",
        )
        artifacts = [disk_artifact, table_artifact]
        if age_recipients_file is not None or age_passphrase is not None:
            from feclora.storage.image_security import (
                encrypt_artifact, encrypt_artifact_with_passphrase,
            )
            encrypt = encrypt_artifact if age_recipients_file is not None else encrypt_artifact_with_passphrase
            artifacts = [
                encrypt(
                    stage / artifact.filename, artifact,
                    age_recipients_file if age_recipients_file is not None else age_passphrase,
                )
                for artifact in artifacts
            ]
        manifest = ImageManifest.from_dict({
            "schema_version": 1, "image_id": image_id, "image_type": "disk",
            "source_size_bytes": source_size, "logical_sector_size": sector_size,
            "partition_table": table_type,
            "partitions": [partition.to_dict() for partition in partitions],
            "artifacts": [artifact.to_dict() for artifact in artifacts],
        })
        manifest_path = stage / names[2]
        fd = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(manifest.to_json())
            stream.flush()
            os.fsync(stream.fileno())
        publish_image_set(repo, stage, [artifact.filename for artifact in artifacts] + [names[2]])
        return manifest
    except (QCOW2ConversionError, ImageSecurityError, OSError, ValueError) as exc:
        raise QCOW2CaptureError(f"QCOW2 disk capture failed: {exc}") from exc
    finally:
        shutil.rmtree(stage, ignore_errors=True)
