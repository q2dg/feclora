"""Semantic catalogue for the GTK local storage operation selector.

The tuple order is the persisted UI selector order. Application logic must use
operation IDs rather than relying on numeric Gtk.DropDown positions.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CaptureOperation:
    operation_id: str
    label_key: str
    category: str


CAPTURE_OPERATIONS: tuple[CaptureOperation, ...] = (
    CaptureOperation("capture_disk", "cap_capture_disk", "capture"),
    CaptureOperation("capture_partition", "cap_capture_partition", "capture"),
    CaptureOperation("capture_logical_volume", "cap_capture_lv", "capture"),
    CaptureOperation("capture_stratis_filesystem", "cap_capture_stratis", "capture"),
    CaptureOperation("capture_btrfs_subvolume", "cap_capture_btrfs", "capture"),
    CaptureOperation("receive_btrfs_subvolume", "cap_receive_btrfs", "capture"),
    CaptureOperation("recover_disk", "cap_recover_disk", "recovery"),
    CaptureOperation("finalize_recovery", "cap_finalize_recovery", "recovery"),
    CaptureOperation("restore_disk", "cap_restore_disk", "restore"),
    CaptureOperation("restore_partition", "cap_restore_partition", "restore"),
    CaptureOperation("restore_logical_volume", "cap_restore_lv", "restore"),
    CaptureOperation("clone_disk", "cap_clone_disk", "clone"),
    CaptureOperation("clone_disk_batch", "cap_clone_disk_batch", "clone"),
    CaptureOperation("clone_partition", "cap_clone_partition", "clone"),
    CaptureOperation("restore_stratis_filesystem", "cap_restore_stratis", "restore"),
    CaptureOperation("build_recovery_iso", "cap_recovery_iso", "artifact"),
    CaptureOperation("build_deployment_bundle", "cap_deployment_bundle", "artifact"),
    CaptureOperation("restore_proportional_disk", "cap_proportional_restore", "restore"),
    CaptureOperation("capture_p2v", "cap_capture_qcow2", "capture"),
)

CAPTURE_OPERATION_BY_ID = {
    operation.operation_id: operation for operation in CAPTURE_OPERATIONS
}


def capture_operation_id(index: int) -> str | None:
    """Return the semantic ID for a selector position, or None if invalid."""
    if isinstance(index, bool) or not isinstance(index, int):
        return None
    if 0 <= index < len(CAPTURE_OPERATIONS):
        return CAPTURE_OPERATIONS[index].operation_id
    return None


def capture_operation_index(operation_id: str) -> int:
    """Return the selector position for a semantic ID."""
    for index, operation in enumerate(CAPTURE_OPERATIONS):
        if operation.operation_id == operation_id:
            return index
    raise KeyError(operation_id)
