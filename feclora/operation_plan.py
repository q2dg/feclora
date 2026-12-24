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
