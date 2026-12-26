"""Root-owned worker for durable local storage operations."""
from __future__ import annotations

import argparse
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import stat
import sys
import signal
import time
from pathlib import Path
from typing import Any

from feclora.storage.local_operations import (
    LocalOperationError, LocalOperationStore, TERMINAL_STATES,
)

RUNTIME = Path("/run/feclora")
DEVICE_LOCKS = RUNTIME / "local-operation-locks"

# Stable vocabulary shared by every engine and the GTK operation history.
_PROGRESS_PHASES = frozenset({
    "preflight", "reading", "capturing", "compressing", "encrypting",
    "transferring", "publishing", "verifying", "restoring",
    "cloning", "checking", "finalizing", "working",
})
_DIAGNOSTIC_CATEGORIES = frozenset({
    "permission", "device", "read_error", "filesystem", "network", "credentials",
    "integrity", "capacity", "cancelled", "unsupported", "internal",
})
_OPERATION_DEFAULT_PHASE = {
    "capture_disk": "capturing",
    "capture_partition": "capturing",
    "capture_logical_volume": "capturing",
    "capture_stratis_filesystem": "capturing",
    "capture_btrfs_subvolume": "capturing",
    "receive_btrfs_subvolume": "restoring",
    "recover_disk": "reading",
    "finalize_recovery": "finalizing",
    "restore_disk": "restoring",
    "restore_proportional_disk": "restoring",
    "execute_restore_profile": "restoring",
    "restore_partition": "restoring",
    "restore_logical_volume": "restoring",
    "restore_stratis_filesystem": "restoring",
    "clone_disk": "cloning",
    "clone_disk_batch": "cloning",
    "clone_partition": "cloning",
    "extract_partition_image": "reading",
    "build_recovery_iso": "working",
}


def _diagnostic_category(exc: BaseException) -> str:
    """Map an exception to a bounded, non-sensitive operator diagnostic category."""
    explicit_category = getattr(exc, "diagnostic_category", None)
    if explicit_category in _DIAGNOSTIC_CATEGORIES:
        return explicit_category
    number = getattr(exc, "errno", None)
    if number in {errno.EACCES, errno.EPERM, errno.EROFS}:
        return "permission"
    if number in {errno.ENOSPC, getattr(errno, "EDQUOT", -1)}:
        return "capacity"
    if number in {errno.ENODEV, errno.ENXIO, errno.EIO, errno.ESTALE}:
        return "device"
    if number in {
        errno.ECONNABORTED, errno.ECONNREFUSED, errno.ECONNRESET,
        errno.EHOSTUNREACH, errno.ENETDOWN, errno.ENETUNREACH,
        errno.ETIMEDOUT,
    }:
        return "network"
    name = type(exc).__name__.lower()
    if "credential" in name or "secret" in name:
        return "credentials"
    if "integrity" in name or "digest" in name:
        return "integrity"
    if "sftp" in name or "ssh" in name or "network" in name:
        return "network"
    if "unsupported" in name or isinstance(exc, NotImplementedError):
        return "unsupported"
    if isinstance(exc, (PermissionError,)):
        return "permission"
    return "internal"


class LocalOperationCancelled(Exception):
    """Raised by the worker after systemd requests an orderly stop."""


def _cancel_on_sigterm(_signum: int, _frame: Any) -> None:
    raise LocalOperationCancelled("cancellation requested by operator")


class _ProgressForwarder:
    """Consume the existing operation engine's NDJSON and persist safe progress."""

    def __init__(
        self, store: LocalOperationStore, operation_id: str, *, default_phase: str = "working",
    ) -> None:
        self.store = store
        self.operation_id = operation_id
        self.default_phase = default_phase if default_phase in _PROGRESS_PHASES else "working"
        self.buffer = ""
        self.started_at = time.monotonic()
        self.last_progress_at: float | None = None
        self.last_bytes_done: int | None = None

    def write(self, value: str) -> int:
        self.buffer += value
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            self._line(line)
        return len(value)

    def flush(self) -> None:
        if self.buffer:
            self._line(self.buffer)
            self.buffer = ""

    def _line(self, line: str) -> None:
        if not line or len(line) > 16 * 1024:
            return
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(event, dict) or event.get("event") != "progress":
            return
        details: dict[str, Any] = {}
        for key in ("bytes_done", "bytes_total", "target_index", "target_count"):
            value = event.get(key)
            if key in {"bytes_done", "bytes_total"} and value is None:
                details[key] = None
            elif isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                details[key] = value
        now = time.monotonic()
        details["elapsed_seconds"] = round(max(0.0, now - self.started_at), 3)
        phase = event.get("phase")
        details["phase"] = phase if isinstance(phase, str) and phase in _PROGRESS_PHASES else self.default_phase
        category = event.get("diagnostic_category")
        if isinstance(category, str) and category in _DIAGNOSTIC_CATEGORIES:
            details["diagnostic_category"] = category
        bytes_done = details.get("bytes_done")
        if isinstance(bytes_done, int) and not isinstance(bytes_done, bool):
            if (self.last_bytes_done is not None and self.last_progress_at is not None
                    and bytes_done >= self.last_bytes_done and now > self.last_progress_at):
                details["bytes_per_second"] = round(
                    (bytes_done - self.last_bytes_done) / (now - self.last_progress_at), 1,
                )
            self.last_bytes_done = bytes_done
            self.last_progress_at = now
        else:
            # A missing or non-numeric counter breaks the sampling interval.
            self.last_bytes_done = None
            self.last_progress_at = None
        if isinstance(event.get("message"), str):
            details["message"] = event["message"][:256]
        self.store.append(self.operation_id, "progress", details)


def _device_lock_fds(params: dict[str, Any]) -> list[int]:
    """Lock physical block-device identities, not just potentially aliased paths."""
    device_paths = {
        value for key, value in params.items()
        if key in {"source", "target"} and isinstance(value, str)
    }
    targets = params.get("targets")
    if isinstance(targets, list):
        device_paths.update(value for value in targets if isinstance(value, str))
    devices = sorted(device_paths)
    RUNTIME.mkdir(mode=0o755, parents=True, exist_ok=True)
    runtime_info = os.lstat(RUNTIME)
    if (not stat.S_ISDIR(runtime_info.st_mode) or stat.S_ISLNK(runtime_info.st_mode)
            or runtime_info.st_uid != 0 or runtime_info.st_mode & 0o022):
        raise LocalOperationError("Feclora runtime directory is unsafe")
    DEVICE_LOCKS.mkdir(mode=0o700, exist_ok=True)
    directory_info = os.lstat(DEVICE_LOCKS)
    if (not stat.S_ISDIR(directory_info.st_mode) or stat.S_ISLNK(directory_info.st_mode)
            or directory_info.st_uid != 0 or directory_info.st_mode & 0o077):
        raise LocalOperationError("device lock directory is unsafe")
    os.chmod(DEVICE_LOCKS, 0o700)
    identities: dict[tuple[int, int], str] = {}
    for device in devices:
        try:
            info = os.stat(device)
        except OSError as exc:
            raise LocalOperationError(f"cannot resolve block device {device}: {exc}") from exc
        if not stat.S_ISBLK(info.st_mode):
            raise LocalOperationError(f"{device} is not a block device")
        identities[(os.major(info.st_rdev), os.minor(info.st_rdev))] = device
    fds: list[int] = []
    try:
        for major_minor, device in sorted(identities.items()):
            identity = f"{major_minor[0]}:{major_minor[1]}"
            digest = hashlib.sha256(identity.encode("ascii")).hexdigest()
            path = DEVICE_LOCKS / (digest + ".lock")
            fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
                os.close(fd)
                raise LocalOperationError("device lock file is unsafe")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                os.close(fd)
                raise LocalOperationError(f"device {device} is already in use by another Feclora operation") from exc
            fds.append(fd)
        # Re-resolve after acquiring locks to close a device-node replacement race.
        for major_minor, device in identities.items():
            info = os.stat(device)
            if (not stat.S_ISBLK(info.st_mode)
                    or (os.major(info.st_rdev), os.minor(info.st_rdev)) != major_minor):
                raise LocalOperationError(f"block device identity changed while locking {device}")
        return fds
    except Exception:
        for fd in reversed(fds):
            os.close(fd)
        raise


def _safe_operation_result(action: str, result: dict[str, Any]) -> dict[str, Any]:
    """Keep only bounded, typed engine results in the durable operation journal."""
    allowed = {
        "profile_id", "image_id", "image_type", "image_format", "source_image_id", "target",
        "source", "target_directory", "send_mode", "bytes_copied", "verified",
        "encrypted", "compression", "encryption", "artifact_count", "repository_path",
        "output_path", "restored_size_bytes", "source_size_bytes", "filesystem_plan",
        "sha256", "virtual_size_bytes", "file_size_bytes", "artifacts_verified",
        "published", "manifest_sha256", "payload_size_bytes", "boot_catalog_preserved",
        "bundle_id", "job_id", "client_count", "transport", "file_count",
        "bundle_manifest", "output_directory",
    }
    safe = {
        key: value for key, value in result.items()
        if key in allowed and isinstance(value, (str, int, bool, type(None), list))
    }
    if action == "clone_disk_batch":
        for key in ("target_count", "completed_count", "failed_count"):
            value = result.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                safe[key] = value
        if isinstance(result.get("cancelled"), bool):
            safe["cancelled"] = result["cancelled"]
        raw_results = result.get("results")
        if isinstance(raw_results, list):
            outcomes = []
            for item in raw_results[:32]:
                if not isinstance(item, dict):
                    continue
                target = item.get("target")
                status = item.get("status")
                if not isinstance(target, str) or not target.startswith("/dev/"):
                    continue
                if status not in {"completed", "failed", "cancelled", "not_started"}:
                    continue
                outcome: dict[str, Any] = {"target": target[:128], "status": status}
                copied = item.get("bytes_copied")
                if isinstance(copied, int) and not isinstance(copied, bool) and copied >= 0:
                    outcome["bytes_copied"] = copied
                error = item.get("error")
                if isinstance(error, str):
                    outcome["error"] = error[:256]
                outcomes.append(outcome)
            safe["results"] = outcomes
    return safe


def execute(operation_id: str) -> int:
    if os.geteuid() != 0:
        raise LocalOperationError("local storage worker must run as root")
    previous_sigterm_handler = signal.getsignal(signal.SIGTERM)
    store: LocalOperationStore | None = None
    definition: dict[str, Any] | None = None
    fds: list[int] = []
    try:
        # Install the handler inside the protected region: startup itself can be
        # interrupted while opening the journal or loading the immutable job.
        signal.signal(signal.SIGTERM, _cancel_on_sigterm)
        store = LocalOperationStore()
        definition = store.definition(operation_id)
        status = store.status(operation_id)
        if status["state"] != "queued":
            raise LocalOperationError("only a queued operation can be started")
        store.append(operation_id, "preflight", {"message": "Validating operation definition and device locks"})
        # Reuse the existing host-wide Server/Client/storage exclusion lock.
        from feclora.api import _execute_operation, _storage_operation_lock
        execution_params = dict(definition["params"])
        if (
            definition["action"] in {"capture_disk", "capture_partition"}
            and execution_params.get("encrypt_passphrase")
        ) or (
            definition["action"] in {"restore_disk", "restore_partition"}
            and execution_params.get("decrypt_passphrase")
        ):
            from feclora.storage.capture_passphrase import consume
            execution_params["age_passphrase"] = consume(operation_id)
        with _storage_operation_lock():
            fds = _device_lock_fds(definition["params"])
            # The engine revalidates device paths, repository identity,
            # destructive typed confirmation and image security immediately
            # before it performs storage I/O.
            store.append(operation_id, "running", {"action": definition["action"]})
            forwarder = _ProgressForwarder(
                store, operation_id,
                default_phase=_OPERATION_DEFAULT_PHASE.get(definition["action"], "working"),
            )
            with contextlib.redirect_stdout(forwarder):
                result = _execute_operation(
                    definition["action"], execution_params, operation_id,
                )
                forwarder.flush()
            store.append(operation_id, "verifying", {"message": "Storage engine returned successfully"})
            safe_result = _safe_operation_result(definition["action"], result)
            store.append(operation_id, "completed", safe_result)
        return 0
    except LocalOperationCancelled:
        # SIGTERM may arrive during startup, before the definition is loaded.
        # Re-open the store if initialization itself was interrupted.
        if store is None:
            store = LocalOperationStore()
        current = store.status(operation_id)["state"]
        if current == "verifying":
            # The storage engine has already returned successfully. The state
            # machine deliberately does not allow verifying -> cancelled; record
            # interruption rather than masking SIGTERM with an invalid transition.
            store.append(operation_id, "interrupted", {
                "reason": "worker received a stop signal while finalizing the completed engine result",
            })
        elif current not in TERMINAL_STATES:
            action = definition["action"] if definition is not None else ""
            destructive = action.startswith(("restore_", "clone_")) or action == "execute_restore_profile"
            store.append(operation_id, "cancelled", {
                "reason": "operator requested cancellation; worker and child processes were stopped",
                "destination_may_be_partial": bool(destructive and current == "running"),
            })
        # A controlled cancellation is a normal terminal outcome for systemd,
        # not a failed service invocation. ExecStopPost remains idempotent.
        return 0
    except BaseException as exc:
        if store is not None:
            try:
                current = store.status(operation_id)["state"]
                if current not in TERMINAL_STATES:
                    store.append(operation_id, "failed", {
                        "error_type": type(exc).__name__,
                        "diagnostic_category": _diagnostic_category(exc),
                        "error": str(exc)[:512],
                    })
            except Exception:
                pass
        raise
    finally:
        if definition is not None and (
            (definition["action"] in {"capture_disk", "capture_partition"}
             and definition["params"].get("encrypt_passphrase"))
            or (definition["action"] in {"restore_disk", "restore_partition", "extract_partition_image"}
                and definition["params"].get("decrypt_passphrase"))
        ):
            try:
                from feclora.storage.capture_passphrase import discard
                discard(operation_id)
            except Exception:
                pass
        signal.signal(signal.SIGTERM, previous_sigterm_handler)
        for fd in reversed(fds):
            os.close(fd)


def mark_interrupted(operation_id: str) -> int:
    if os.geteuid() != 0:
        raise LocalOperationError("local storage recovery must run as root")
    store = LocalOperationStore()
    store.mark_interrupted(operation_id)
    return 0


def recover_interrupted() -> int:
    if os.geteuid() != 0:
        raise LocalOperationError("local operation recovery must run as root")
    store = LocalOperationStore()
    recovered = 0
    inspection_errors = 0
    for operation_id in store.operation_ids():
        try:
            report = store.status(operation_id)
            if report["state"] not in TERMINAL_STATES:
                store.mark_interrupted(operation_id)
                recovered += 1
        except Exception as exc:
            # One damaged journal must not prevent recovery of unrelated jobs.
            print(
                f"Cannot reconcile local operation {operation_id}: {str(exc)[:256]}",
                file=sys.stderr,
            )
            inspection_errors += 1
    print(
        f"Marked {recovered} unfinished local operation(s) interrupted; "
        f"{inspection_errors} operation(s) need manual journal inspection. "
        "No operation was resumed."
    )
    return 1 if inspection_errors else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Feclora durable local storage worker")
    parser.add_argument("--operation-id")
    parser.add_argument("--mark-interrupted", action="store_true")
    parser.add_argument("--recover", action="store_true")
    args = parser.parse_args(argv)
    if args.recover and (args.operation_id or args.mark_interrupted):
        parser.error("--recover cannot be combined with --operation-id or --mark-interrupted")
    if not args.recover and not args.operation_id:
        parser.error("--operation-id is required unless --recover is selected")
    try:
        if args.recover:
            return recover_interrupted()
        return mark_interrupted(args.operation_id) if args.mark_interrupted else execute(args.operation_id)
    except Exception as exc:
        print(f"feclora local operation: {str(exc)[:512]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
