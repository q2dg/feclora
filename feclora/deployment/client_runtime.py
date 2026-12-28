"""Client-side image save/restore execution over the deployment TCP connection.

The caller must first complete the plain-TCP deployment control handshake and obtain explicit
local device authorization. The selected /dev path and typed confirmation stay
inside this Client process; only a human-readable target description is sent
to the Server. Image payloads are transferred over the same plain-TCP
connection and verified before any restore write.
"""
from __future__ import annotations

import os
import shutil
import stat
from typing import Any, Callable

from feclora.deployment.artifact_transfer import (
    ImageTransferError, TRANSFER_IDLE_TIMEOUT_SECONDS, receive_image_set, send_image_set,
 )
from feclora.deployment.control import LocalTargetApproval, receive_control_message, send_control_message
from feclora.deployment.job import DeploymentJob
from feclora.deployment.restore_execution import execute_restore, RestoreExecutionError
from feclora.storage.disk_capture import DiskCaptureError, capture_disk
from feclora.storage.logical_volume_image_capture import LogicalVolumeImageCaptureError, capture_logical_volume_image
from feclora.storage.partition_image_capture import PartitionImageCaptureError, capture_partition_image
from feclora.storage.inventory import collect_inventory
from feclora.network.remote_clone import receive_remote_disk


class ClientImageRuntimeError(RuntimeError):
    """A Client image save/restore operation failed closed."""


def execute_client_image_job(
    job: DeploymentJob,
    connection: Any,
    approval: LocalTargetApproval,
    *,
    repository: str | os.PathLike[str],
    age_passphrase: str | bytearray | None = None,
    encrypt_image: bool = False,
    compression: str = "gzip",
    compression_level: int | None = 6,
    progress_callback: Callable[[int, int | None], None] | None = None,
    transfer_progress_callback: Callable[[int, int], None] | None = None,
    pre_write_callback: Callable[[], None] | None = None,
    executables: dict[str, str | None] | None = None,
    direct_save: bool = False,
    save_image_callback: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Run one whole-disk image job over the deployment TCP connection after local approval."""
    local_device_path = approval.device_path
    confirmation = approval.confirmation
    if not isinstance(local_device_path, str) or not local_device_path.startswith("/dev/"):
        raise ClientImageRuntimeError("local device selection must be an absolute /dev path")
    try:
        info = os.lstat(local_device_path)
    except OSError as exc:
        raise ClientImageRuntimeError(f"cannot inspect locally selected device: {exc}") from exc
    if not stat.S_ISBLK(info.st_mode):
        raise ClientImageRuntimeError("local device selection must resolve to a block device")
    connection.settimeout(TRANSFER_IDLE_TIMEOUT_SECONDS)
    if job.operation == "clone":
        required = f"ERASE {local_device_path}"
        if confirmation != required:
            raise ClientImageRuntimeError(f"explicit local clone-target confirmation required: {required}")
        try:
            result = receive_remote_disk(
                connection,
                target_path=local_device_path,
                confirmation=confirmation,
                progress_callback=progress_callback,
                executables=executables,
            )
            return True, (
                f"remote {job.target_type} clone verified: {result.byte_count} bytes, "
                f"SHA-256 {result.readback_sha256}"
            )
        except Exception as exc:
            raise ClientImageRuntimeError(f"remote {job.target_type} clone failed: {exc}") from exc
    if job.operation == "restore":
        required = f"ERASE {local_device_path}"
        if confirmation != required:
            raise ClientImageRuntimeError(f"explicit local restore confirmation required: {required}")
        try:
            offer = receive_control_message(connection, expected_type="transfer_offer")
            if (set(offer) != {"type", "job_id", "image_id"}
                    or offer.get("job_id") != job.job_id
                    or offer.get("image_id") != job.image_id):
                raise ClientImageRuntimeError("Server image offer is not bound to this armed job")
            manifest_path = receive_image_set(
                connection, repository, expected_image_id=job.image_id,
                progress_callback=transfer_progress_callback,
            )
            execute_restore(
                manifest_path, repository, local_device_path,
                target_type=job.target_type,
                confirmation=f"ERASE {local_device_path}",
                age_passphrase=(bytes(age_passphrase).decode("utf-8") if isinstance(age_passphrase, bytearray) else age_passphrase),
                progress_callback=progress_callback,
                pre_write_callback=pre_write_callback,
                executables=executables,
            )
            return True, f"image {job.image_id} restored and destination read-back verified"
        except (ImageTransferError, RestoreExecutionError, OSError) as exc:
            raise ClientImageRuntimeError(f"restore failed: {exc}") from exc

    if job.operation == "save":
        if not isinstance(encrypt_image, bool):
            raise ClientImageRuntimeError("encrypt_image must be a boolean")
        if encrypt_image:
            if isinstance(age_passphrase, bytearray):
                age_passphrase = bytes(age_passphrase).decode("utf-8")
            if (not isinstance(age_passphrase, str) or not age_passphrase
                    or len(age_passphrase.encode("utf-8")) > 1024
                    or any(char in age_passphrase for char in "\r\n\x00")):
                raise ClientImageRuntimeError(
                    "a valid coordinator age passphrase is required when image encryption is enabled"
                )
        elif age_passphrase is not None:
            raise ClientImageRuntimeError(
                "an age passphrase was supplied while image encryption is disabled"
            )
        required = f"READ {local_device_path}"
        if confirmation != required:
            raise ClientImageRuntimeError(f"explicit local capture confirmation required: {required}")
        try:
            if job.target_type == "logical_volume":
                capture_logical_volume_image(
                    local_device_path, job.image_id, repository, collect_inventory(),
                    compression=compression, compression_level=compression_level,
                    age_passphrase=age_passphrase,
                    progress_callback=progress_callback, executables=executables,
                )
            elif job.target_type == "partition":
                capture_partition_image(
                    local_device_path, job.image_id, os.path.basename(local_device_path),
                    repository, compression=compression,
                    compression_level=compression_level,
                    age_passphrase=age_passphrase, inventory=collect_inventory(),
                    progress_callback=progress_callback, executables=executables,
                )
            else:
                capture_disk(
                    local_device_path, job.image_id, repository,
                    compression=compression, compression_level=compression_level,
                    age_passphrase=age_passphrase,
                    progress_callback=progress_callback,
                    executables=executables,
                )
            manifest_path = os.path.join(os.fspath(repository), job.image_id + ".manifest.json")
            if direct_save:
                if save_image_callback is not None:
                    save_image_callback(manifest_path)
                send_control_message(connection, {
                    "type": "transfer_ready", "job_id": job.job_id,
                    "image_id": job.image_id, "direct_repository": True,
                })
                return True, (f"image {job.image_id} captured and encrypted with age, then committed directly to the Client repository" if encrypt_image else f"image {job.image_id} captured and committed directly to the Client repository")
            send_control_message(connection, {
                "type": "transfer_ready", "job_id": job.job_id,
                "image_id": job.image_id,
            })
            send_image_set(
                connection, repository, manifest_path,
                expected_image_id=job.image_id,
                progress_callback=transfer_progress_callback,
            )
            return True, (f"image {job.image_id} captured and encrypted with age, then transferred" if encrypt_image else f"image {job.image_id} captured without age encryption and transferred")
        except (ImageTransferError, DiskCaptureError, LogicalVolumeImageCaptureError, PartitionImageCaptureError, OSError) as exc:
            raise ClientImageRuntimeError(f"capture/transfer failed: {exc}") from exc

    raise ClientImageRuntimeError("unsupported deployment operation")
