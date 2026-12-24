"""Sequential, fail-independent local whole-disk cloning to multiple targets."""
from __future__ import annotations

from typing import Any, Callable, Sequence

from .disk_clone import DiskCloneCancelled, DiskCloneError, clone_disk


class DiskCloneBatchError(ValueError):
    """The batch request is malformed and no destination has been touched."""


def batch_confirmation(source: str, targets: Sequence[str]) -> str:
    """Return the exact operator confirmation phrase for a batch."""
    return f"CLONE {source} TO {', '.join(targets)}"


def clone_disks(
    source_path: str,
    target_paths: Sequence[str],
    *,
    confirmation: str,
    clone_one: Callable[..., int] = clone_disk,
    progress_callback: Callable[[int, int, int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Clone to each target sequentially, recording independent per-target outcomes.

    All request-shape checks and the batch confirmation are completed before
    the first destructive call. Each destination is then revalidated by
    clone_disk immediately before it is written. A failure on one target does
    not conceal earlier successes; cancellation stops the remaining targets.
    """
    if not isinstance(source_path, str) or not source_path.startswith("/dev/"):
        raise DiskCloneBatchError("source must be an absolute /dev/ path")
    if not isinstance(target_paths, (list, tuple)) or not target_paths:
        raise DiskCloneBatchError("at least one destination disk is required")
    targets = list(target_paths)
    if any(not isinstance(path, str) or not path.startswith("/dev/") for path in targets):
        raise DiskCloneBatchError("every destination must be an absolute /dev/ path")
    if len(targets) != len(set(targets)):
        raise DiskCloneBatchError("destination disks must be unique")
    if source_path in targets:
        raise DiskCloneBatchError("source disk cannot also be a destination")
    if len(targets) > 32:
        raise DiskCloneBatchError("a batch is limited to 32 destination disks")
    expected = batch_confirmation(source_path, targets)
    if confirmation != expected:
        raise DiskCloneBatchError(f"explicit batch confirmation required: {expected}")

    results: list[dict[str, Any]] = []
    total = len(targets)
    cancelled = False
    for index, target in enumerate(targets, start=1):
        def report(done: int, byte_total: int, message: str, *, _index: int = index) -> None:
            if progress_callback:
                progress_callback(_index, total, done, byte_total, message)

        try:
            copied = clone_one(
                source_path,
                target,
                confirmation=f"ERASE {target}",
                progress_callback=report,
            )
        except DiskCloneCancelled as exc:
            results.append({"target": target, "status": "cancelled", "error": str(exc)})
            cancelled = True
            break
        except (DiskCloneError, OSError, ValueError) as exc:
            results.append({"target": target, "status": "failed", "error": str(exc)})
        else:
            results.append({"target": target, "status": "completed", "bytes_copied": int(copied)})

    remaining = targets[len(results):]
    results.extend({"target": target, "status": "not_started"} for target in remaining)
    completed = sum(item["status"] == "completed" for item in results)
    failed = sum(item["status"] == "failed" for item in results)
    return {
        "source": source_path,
        "target_count": total,
        "completed_count": completed,
        "failed_count": failed,
        "cancelled": cancelled,
        "results": results,
    }
