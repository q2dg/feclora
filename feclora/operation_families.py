"""Shared task-family metadata for the operator workflow landing and selector."""
from __future__ import annotations

from dataclasses import dataclass

from feclora.operation_catalog import CAPTURE_OPERATIONS, CaptureOperation


@dataclass(frozen=True, slots=True)
class OperationFamily:
    family_id: str
    label_key: str
    operation_ids: frozenset[str]


_CLONE = frozenset({"clone_disk", "clone_disk_batch", "clone_partition"})
_IMAGE = frozenset({
    "capture_disk", "capture_partition", "capture_logical_volume",
    "capture_stratis_filesystem", "capture_btrfs_subvolume",
})
_RESTORE = frozenset({
    "restore_disk", "restore_partition", "restore_logical_volume",
    "restore_stratis_filesystem", "restore_proportional_disk",
})
_P2V = frozenset({"capture_p2v"})
_KNOWN = _CLONE | _IMAGE | _RESTORE | _P2V

OPERATION_FAMILIES: tuple[OperationFamily, ...] = (
    OperationFamily("clone", "workflow_family_clone", _CLONE),
    OperationFamily("image", "workflow_family_image", _IMAGE),
    OperationFamily("restore", "workflow_family_restore", _RESTORE),
    OperationFamily("p2v", "workflow_family_p2v", _P2V),
    OperationFamily(
        "advanced", "workflow_family_advanced",
        frozenset(item.operation_id for item in CAPTURE_OPERATIONS) - _KNOWN,
    ),
)

FAMILY_BY_ID = {family.family_id: family for family in OPERATION_FAMILIES}
OPERATION_FAMILY_BY_OPERATION = {
    operation_id: family.family_id
    for family in OPERATION_FAMILIES
    for operation_id in family.operation_ids
}


def operations_for_family(family_id: str) -> tuple[CaptureOperation, ...]:
    """Return catalogue operations in their stable catalogue order."""
    family = FAMILY_BY_ID[family_id]
    return tuple(
        operation for operation in CAPTURE_OPERATIONS
        if operation.operation_id in family.operation_ids
    )


def family_for_operation(operation_id: str) -> str:
    """Return the task family for a known semantic operation ID."""
    return OPERATION_FAMILY_BY_OPERATION[operation_id]
