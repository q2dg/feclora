"""Validated, UI-independent plans for local storage operations.

The plan is a convenience boundary for the GTK frontend, not an authorization
mechanism. The privileged API must continue to revalidate every request.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from feclora.operation_catalog import CAPTURE_OPERATION_BY_ID


DESTRUCTIVE_OPERATIONS = frozenset({
    "restore_disk",
    "restore_partition",
    "restore_logical_volume",
    "restore_stratis_filesystem",
    "restore_proportional_disk",
    "clone_disk",
    "clone_disk_batch",
    "clone_partition",
})


class OperationPlanError(ValueError):
    """Raised when a local operation request cannot form a safe plan."""


@dataclass(frozen=True, slots=True)
class OperationPlan:
    operation_id: str
    parameters: dict[str, Any]
    destructive: bool
    confirmation_phrase: str | None = None



def validate_clone_device_compatibility(source, targets):
    """Require current identity and capacity data for every clone endpoint."""
    source_path = source.get("path")
    source_identity = source.get("major_minor")
    source_size = source.get("size_bytes")
    source_type = source.get("type")
    if not isinstance(source_path, str) or not source_path.strip():
        raise OperationPlanError("clone source path is unavailable")
    if not isinstance(source_identity, str) or not source_identity.strip():
        raise OperationPlanError("clone source identity is unavailable; refresh inventory")
    if source_type not in {"disk", "part"}:
        raise OperationPlanError("clone source type is unavailable or unsupported; refresh inventory")
    if not isinstance(source_size, int) or isinstance(source_size, bool) or source_size <= 0:
        raise OperationPlanError("clone source capacity is unavailable; refresh inventory")
    if not targets:
        raise OperationPlanError("clone requires at least one destination")
    seen_paths = set()
    seen_identities = set()
    for target in targets:
        target_path = target.get("path")
        target_identity = target.get("major_minor")
        target_size = target.get("size_bytes")
        if not isinstance(target_path, str) or not target_path.strip():
            raise OperationPlanError("clone destination path is unavailable")
        if not isinstance(target_identity, str) or not target_identity.strip():
            raise OperationPlanError("clone destination identity is unavailable; refresh inventory")
        if target_path in seen_paths or target_identity in seen_identities:
            raise OperationPlanError("clone destinations must be unique physical devices")
        seen_paths.add(target_path)
        seen_identities.add(target_identity)
        if target_identity == source_identity:
            raise OperationPlanError("clone source and destination resolve to the same device")
        if target.get("type") != source_type:
            raise OperationPlanError("clone source and destination types must match (disk-to-disk or partition-to-partition)")
        if target.get("read_only"):
            raise OperationPlanError("clone destination is marked read-only")
        mountpoints = target.get("mountpoints")
        if mountpoints:
            raise OperationPlanError("clone destination has mounted filesystems; unmount it first")
        if not isinstance(target_size, int) or isinstance(target_size, bool) or target_size <= 0:
            raise OperationPlanError("clone destination capacity is unavailable; refresh inventory")
        if target_size < source_size:
            raise OperationPlanError("clone destination is smaller than the source")


def validate_restore_target_compatibility(image, target):
    """Fail closed when a disk/partition restore target is not safely writable."""
    target_path = target.get("path")
    target_identity = target.get("major_minor")
    target_size = target.get("size_bytes")
    image_size = image.get("source_size_bytes")
    if not isinstance(target_path, str) or not target_path.strip():
        raise OperationPlanError("restore destination path is unavailable")
    if not isinstance(target_identity, str) or not target_identity.strip():
        raise OperationPlanError("restore destination identity is unavailable; refresh inventory")
    if target.get("type") not in {"disk", "part"}:
        raise OperationPlanError("restore destination must be a disk or partition")
    if target.get("read_only"):
        raise OperationPlanError("restore destination is marked read-only")
    if target.get("mountpoints"):
        raise OperationPlanError("restore destination has mounted filesystems; unmount it first")
    expected_image_type = "disk" if target.get("type") == "disk" else "partition"
    if image.get("image_type") != expected_image_type:
        raise OperationPlanError("image type does not match the restore destination")
    if not isinstance(image_size, int) or isinstance(image_size, bool) or image_size <= 0:
        raise OperationPlanError("image source capacity is unavailable; refusing an unverified restore")
    if not isinstance(target_size, int) or isinstance(target_size, bool) or target_size <= 0:
        raise OperationPlanError("restore destination capacity is unavailable; refresh inventory")
    if target_size < image_size:
        raise OperationPlanError("restore destination is smaller than the image source")


def build_operation_plan(
    operation_id: str,
    parameters: Mapping[str, Any],
) -> OperationPlan:
    """Validate request shape and destructive-operation invariants."""
    if operation_id not in CAPTURE_OPERATION_BY_ID:
        raise OperationPlanError("unknown local operation")
    if not isinstance(parameters, Mapping):
        raise OperationPlanError("operation parameters must be an object")

    payload = dict(parameters)
    destructive = operation_id in DESTRUCTIVE_OPERATIONS
    confirmation_phrase: str | None = None

    if destructive:
        target = payload.get("target")
        confirmation = payload.get("confirmation")
        if operation_id == "clone_disk_batch":
            target = payload.get("targets")
            if not isinstance(target, (list, tuple)) or not target:
                raise OperationPlanError("batch clone requires destination disks")
        elif not isinstance(target, str) or not target.strip():
            raise OperationPlanError("destructive operation requires a target")
        if not isinstance(confirmation, str) or not confirmation.strip():
            raise OperationPlanError("destructive operation requires explicit confirmation")
        confirmation_phrase = confirmation

        if operation_id in {"clone_disk", "clone_partition", "clone_disk_batch"}:
            source = payload.get("source")
            if not isinstance(source, str) or not source.strip():
                raise OperationPlanError("clone operation requires a source")
            if operation_id == "clone_disk_batch":
                targets = payload.get("targets")
                if not isinstance(targets, (list, tuple)) or not targets or any(not isinstance(item, str) or not item.strip() for item in targets):
                    raise OperationPlanError("batch clone requires one or more destination disks")
                if len(targets) != len(set(targets)) or source in targets:
                    raise OperationPlanError("batch clone destinations must be unique and differ from source")
            elif source == target:
                raise OperationPlanError("clone source and target must differ")
        elif not isinstance(payload.get("image_id"), str) or not payload["image_id"].strip():
            raise OperationPlanError("restore operation requires an image identifier")

    if operation_id == "build_recovery_iso":
        phrase = payload.get("confirm_build")
        if not isinstance(phrase, str) or not phrase.strip():
            raise OperationPlanError("recovery ISO build requires explicit confirmation")
        confirmation_phrase = phrase

    return OperationPlan(
        operation_id=operation_id,
        parameters=payload,
        destructive=destructive,
        confirmation_phrase=confirmation_phrase,
    )
