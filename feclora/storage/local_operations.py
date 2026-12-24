"""Durable definitions and append-only event journal for local storage jobs.

This module deliberately does not execute storage commands. A privileged worker
must load a validated definition, revalidate its target and authorization, and
then perform the operation. Interrupted jobs are never replayed.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_DIRECTORY = Path("/var/lib/feclora/local-operations")
MAX_DEFINITION_BYTES = 16 * 1024
MAX_EVENT_BYTES = 64 * 1024
MAX_JOURNAL_BYTES = 32 * 1024 * 1024
ZERO_HASH = "0" * 64

TERMINAL_STATES = frozenset({"completed", "failed", "cancelled", "interrupted"})
TRANSITIONS = {
    "queued": {"preflight", "cancelled", "interrupted"},
    "preflight": {"running", "failed", "cancelled", "interrupted"},
    "running": {"verifying", "completed", "failed", "cancelled", "interrupted"},
    "verifying": {"completed", "failed", "interrupted"},
}
DEVICE_RE = re.compile(r"/dev/[A-Za-z0-9_.!/+:-]{1,120}")

class LocalOperationError(RuntimeError):
    """A local operation definition or journal is invalid or unsafe."""

def _pairs_no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise LocalOperationError(f"duplicate JSON field: {key}")
        result[key] = value
    return result

def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")

def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

def _safe_directory(path: Path, *, create: bool) -> int:
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                     | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise LocalOperationError(f"operation directory is unavailable: {exc}") from exc
    info = os.fstat(fd)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077):
        os.close(fd)
        raise LocalOperationError("operation directory must be a private directory owned by the service user")
    os.fchmod(fd, 0o700)
    return fd

def validate_definition(value: Any) -> dict[str, Any]:
    """Validate the versioned, allowlisted operation contract without I/O."""
    if not isinstance(value, dict):
        raise LocalOperationError("operation definition must be a JSON object")
    required = {"schema_version", "operation_id", "action", "params"}
    if set(value) != required:
        raise LocalOperationError("operation definition must contain exactly schema_version, operation_id, action and params")
    if isinstance(value["schema_version"], bool) or value["schema_version"] != SCHEMA_VERSION:
        raise LocalOperationError("unsupported local operation schema_version")
    try:
        operation_id = str(uuid.UUID(value["operation_id"]))
    except (ValueError, TypeError, AttributeError) as exc:
        raise LocalOperationError("operation_id must be a UUID") from exc
    if operation_id != value["operation_id"]:
        raise LocalOperationError("operation_id must use canonical UUID form")
    action, params = value["action"], value["params"]
    fields = {
        "capture_disk": {"source", "image_id", "compression", "encrypt", "image_format", "repository_id", "encrypt_passphrase"},
        "capture_partition": {"source", "image_id", "partition_id", "compression", "encrypt", "repository_id"},
        "capture_logical_volume": {"source", "image_id", "compression", "encrypt", "repository_id"},
        "capture_stratis_filesystem": {"source", "image_id", "compression", "encrypt", "repository_id"},
        "capture_btrfs_subvolume": {"source_path", "image_id", "parent_path", "repository_id", "compression", "encrypt"},
        "receive_btrfs_subvolume": {"image_id", "target_directory", "parent_path", "repository_id"},
        "recover_disk": {"source", "image_id", "retry_passes", "resume", "repository_id"},
        "finalize_recovery": {"job_id", "repository_id"},
        "restore_disk": {"image_id", "target", "confirmation", "repository_id"},
        "restore_proportional_disk": {"image_id", "source", "target", "source_major_minor", "target_major_minor", "confirmation", "repository_id"},
        "execute_restore_profile": {"profile_id", "target", "confirmation", "repository_id"},
        "restore_partition": {"image_id", "target", "confirmation", "repository_id"},
        "restore_logical_volume": {"image_id", "target", "confirmation", "repository_id"},
        "restore_stratis_filesystem": {"image_id", "target", "confirmation", "repository_id"},
        "clone_disk": {"source", "target", "confirmation"},
        "clone_disk_batch": {"source", "targets", "confirmation"},
        "clone_partition": {"source", "target", "confirmation"},
        "extract_partition_image": {"image_id", "selector", "repository_id"},
        "capture_p2v": {"source", "image_id", "repository_id"},
        "import_p2v": {"source_image_id", "image_id", "repository_id"},
        "export_p2v_s3": {"image_id", "source_repository_id", "destination_repository_id"},
        "build_recovery_iso": {"base_iso_path", "image_id", "target_wwn", "target_serial", "confirm_build", "repository_id"},
        "build_deployment_bundle": {"base_iso_path", "image_id", "deployment_job", "bundle_name", "repository_id"},
    }
    if not isinstance(action, str) or action not in fields or not isinstance(params, dict):
        raise LocalOperationError("unsupported local storage operation")
    allowed = fields[action]
    if action == "export_p2v_s3":
        accepted = (allowed, allowed - {"destination_repository_id"})
    else:
        accepted = (allowed, allowed - {"repository_id"})
    if action in {"capture_btrfs_subvolume", "receive_btrfs_subvolume"}:
        accepted = accepted + tuple(item - {"parent_path"} for item in accepted)
    if action == "capture_btrfs_subvolume":
        accepted = accepted + tuple(item - {"compression", "encrypt"} for item in accepted)
    if action == "capture_disk":
        accepted = accepted + tuple(item - {"encrypt_passphrase"} for item in accepted)
        accepted = accepted + tuple(item - {"image_format"} for item in accepted)
    if set(params) not in accepted:
        raise LocalOperationError("operation parameters do not match the selected operation")
    if action == "recover_disk":
        retry_passes = params.get("retry_passes")
        if isinstance(retry_passes, bool) or not isinstance(retry_passes, int) or not 0 <= retry_passes <= 10:
            raise LocalOperationError("retry_passes must be an integer between 0 and 10")
        if not isinstance(params.get("resume"), bool):
            raise LocalOperationError("resume must be boolean")
    if action == "import_p2v":
        if params.get("source_image_id") == params.get("image_id"):
            raise LocalOperationError("P2V import must publish under a new image identifier")
    if action == "build_deployment_bundle":
        from feclora.deployment.job import DeploymentJob, JobValidationError
        try:
            job = DeploymentJob.from_dict(params.get("deployment_job"))
        except JobValidationError as exc:
            raise LocalOperationError(f"deployment_job is invalid: {exc}") from exc
        if (job.operation != "restore" or job.image_id != params.get("image_id")
                or job.repository_id != params.get("repository_id")
                or job.start_policy != "automatic"):
            raise LocalOperationError("deployment_job must be an automatic restore for the selected image and repository")
        if not isinstance(params.get("bundle_name"), str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", params["bundle_name"]
        ):
            raise LocalOperationError("bundle_name is invalid")
        if len(job.to_json().encode("utf-8")) > 65536:
            raise LocalOperationError("deployment_job exceeds the answer-file size limit")
    if action in {"build_recovery_iso", "build_deployment_bundle"}:
        path = params.get("base_iso_path")
        if (not isinstance(path, str) or not path.startswith("/") or len(path) > 4096
                or "\x00" in path or os.path.normpath(path) != path):
            raise LocalOperationError("base_iso_path must be an absolute normalized file path")
    if action == "build_recovery_iso":
        if params.get("confirm_build") != f"BUILD {params.get('image_id')}":
            raise LocalOperationError("recovery ISO build confirmation does not match the selected image")
        for key in ("target_wwn", "target_serial"):
            selector_value = params.get(key)
            if selector_value is not None and (
                not isinstance(selector_value, str) or not selector_value or len(selector_value) > 128
                or (key == "target_wwn" and not re.fullmatch(r"[A-Za-z0-9_.:-]{4,128}", selector_value))
                or (key == "target_serial" and not re.fullmatch(r"[A-Za-z0-9_.:+/-]{1,128}", selector_value))
            ):
                raise LocalOperationError(f"{key} is invalid")
        if params.get("target_wwn") is None and params.get("target_serial") is None:
            raise LocalOperationError("recovery ISO requires a target WWN and/or serial selector")
    for key in ("source_path", "parent_path", "target_directory"):
        if key in params:
            path = params[key]
            if (path is not None and (
                not isinstance(path, str) or not path.startswith("/") or len(path) > 4096
                or "\x00" in path or os.path.normpath(path) != path
            )):
                raise LocalOperationError(f"{key} must be an absolute normalized path")
    if action == "capture_btrfs_subvolume" and not isinstance(params.get("source_path"), str):
        raise LocalOperationError("source_path is required")
    if action == "receive_btrfs_subvolume" and not isinstance(params.get("target_directory"), str):
        raise LocalOperationError("target_directory is required")
    for key in ("source", "target"):
        if key in params:
            device = params[key]
            if (not isinstance(device, str) or not DEVICE_RE.fullmatch(device)
                    or ".." in device.split("/") or os.path.normpath(device) != device):
                raise LocalOperationError(f"{key} must be a normalized /dev device path")
    if action == "execute_restore_profile":
        if "repository_id" not in params:
            raise LocalOperationError("restore profile execution requires a persistent filesystem repository")
        try:
            profile_id = str(uuid.UUID(params.get("profile_id")))
        except (ValueError, TypeError, AttributeError) as exc:
            raise LocalOperationError("profile_id must be a canonical UUID") from exc
        if profile_id != params.get("profile_id"):
            raise LocalOperationError("profile_id must be a canonical UUID")
        if params.get("confirmation") != f"ERASE {params.get('target')}":
            raise LocalOperationError("restore profile confirmation does not match its target")
    if action == "restore_proportional_disk":
        for key in ("source_major_minor", "target_major_minor"):
            if not isinstance(params.get(key), str) or not re.fullmatch(r"[0-9]+:[0-9]+", params[key]):
                raise LocalOperationError(f"{key} must be a kernel major:minor device identity")
        if params.get("source") == params.get("target") or params.get("source_major_minor") == params.get("target_major_minor"):
            raise LocalOperationError("proportional restore source and target must be different physical disks")
    for key in ("image_id", "partition_id", "source_image_id", "job_id"):
        if key in params and (not isinstance(params[key], str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", params[key])):
            raise LocalOperationError(f"{key} is invalid")
    for key in ("source_repository_id", "destination_repository_id"):
        if key in params and (not isinstance(params[key], str)
                or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", params[key])):
            raise LocalOperationError(f"{key} is invalid")
    if "repository_id" in params and (not isinstance(params["repository_id"], str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", params["repository_id"])):
        raise LocalOperationError("repository_id is invalid")
    if action == "clone_disk_batch":
        source = params.get("source")
        targets = params.get("targets")
        if (not isinstance(source, str) or not source.startswith("/dev/")
                or not isinstance(targets, list) or not 1 <= len(targets) <= 32
                or any(not isinstance(item, str) or not item.startswith("/dev/") for item in targets)
                or len(targets) != len(set(targets)) or source in targets):
            raise LocalOperationError("batch clone requires a source and 1 to 32 unique, distinct destination disks")
    if action == "clone_partition":
        expected_confirmation = f"ERASE {params.get('target')} FROM {params.get('source')}"
    elif action == "clone_disk_batch":
        expected_confirmation = f"CLONE {params.get('source')} TO {', '.join(params.get('targets', []))}"
    elif action.startswith("restore_") or action == "clone_disk":
        expected_confirmation = f"ERASE {params.get('target')}"
    else:
        expected_confirmation = None
    if expected_confirmation is not None and params.get("confirmation") != expected_confirmation:
        raise LocalOperationError("destructive operation confirmation does not match its target and source")
    if action in {"capture_disk", "capture_partition", "capture_logical_volume", "capture_stratis_filesystem"} or (
        action == "capture_btrfs_subvolume" and ("compression" in params or "encrypt" in params)
    ):
        if params.get("compression") not in {"none", "gzip", "xz", "zstd", "lz4"}:
            raise LocalOperationError("unsupported compression")
        if not isinstance(params.get("encrypt"), bool):
            raise LocalOperationError("encrypt must be boolean")
        if action == "capture_disk":
            image_format = params.get("image_format", "raw")
            if not isinstance(image_format, str) or image_format not in {"raw", "qcow2", "bundle"}:
                raise LocalOperationError("whole-disk image_format must be raw, qcow2 or bundle")
            if image_format == "qcow2" and (params.get("compression") != "none" or params.get("encrypt")):
                raise LocalOperationError("QCOW2 capture does not support separate compression or age encryption")
            if image_format == "bundle" and params.get("encrypt"):
                raise LocalOperationError("Disk bundle capture does not yet support age encryption")
        if "encrypt_passphrase" in params:
            if not isinstance(params["encrypt_passphrase"], bool):
                raise LocalOperationError("encrypt_passphrase must be boolean")
            if params["encrypt_passphrase"] and not params.get("encrypt"):
                raise LocalOperationError("passphrase encryption requires encrypt=true")
            if action != "capture_disk" and params["encrypt_passphrase"]:
                raise LocalOperationError("passphrase encryption is currently supported only for whole-disk capture")
    if action == "extract_partition_image" and (
        not isinstance(params.get("selector"), str) or not params["selector"] or len(params["selector"]) > 256
    ):
        raise LocalOperationError("selector is invalid")
    # Return a detached JSON-compatible copy; never retain caller-owned mappings.
    try:
        encoded = _canonical(value)
        if len(encoded) > MAX_DEFINITION_BYTES:
            raise LocalOperationError("operation definition exceeds the size limit")
        return json.loads(encoded.decode("ascii"))
    except (TypeError, ValueError, UnicodeError) as exc:
        raise LocalOperationError(f"operation definition is not valid JSON data: {exc}") from exc

class LocalOperationStore:
    """Persist immutable job definitions and hash-chained state/progress events."""

    def __init__(self, directory: str | os.PathLike[str] = DEFAULT_DIRECTORY):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = _safe_directory(self.directory, create=False)
        os.close(fd)

    def _name(self, operation_id: str, suffix: str) -> str:
        try:
            normalized = str(uuid.UUID(operation_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise LocalOperationError("operation_id must be a UUID") from exc
        if normalized != operation_id:
            raise LocalOperationError("operation_id must use canonical UUID form")
        return f"{normalized}.{suffix}"

    def submit(self, action: str, params: dict[str, Any], *, operation_id: str | None = None) -> str:
        identifier = operation_id or str(uuid.uuid4())
        definition = validate_definition({
            "schema_version": SCHEMA_VERSION, "operation_id": identifier,
            "action": action, "params": params,
        })
        payload = _canonical(definition)
        directory_fd = _safe_directory(self.directory, create=False)
        try:
            fd = os.open(self._name(identifier, "json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=directory_fd)
            try:
                try:
                    view = memoryview(payload + b"\n")
                    while view:
                        written = os.write(fd, view)
                        if written <= 0:
                            raise LocalOperationError("short write while persisting operation definition")
                        view = view[written:]
                    os.fsync(fd)
                    os.fsync(directory_fd)
                except Exception as exc:
                    try:
                        os.unlink(self._name(identifier, "json"), dir_fd=directory_fd)
                        os.fsync(directory_fd)
                    except OSError as rollback_exc:
                        if hasattr(exc, "add_note"):
                            exc.add_note(f"operation definition rollback also failed: {rollback_exc}")
                    raise
            finally:
                os.close(fd)
        except FileExistsError as exc:
            raise LocalOperationError("operation identifier already exists") from exc
        except OSError as exc:
            raise LocalOperationError(f"cannot persist operation definition: {exc}") from exc
        finally:
            os.close(directory_fd)
        details = {"action": action}
        for key in ("source", "target", "image_id"):
            if key in definition["params"]:
                details[key] = definition["params"][key]
        try:
            self.append(identifier, "queued", details)
        except Exception as exc:
            # The definition and its initial queued event form one submission.
            # Remove both only when the journal is absent or was rolled back to
            # empty; preserve non-empty evidence if append rollback itself failed.
            cleanup_fd = -1
            try:
                cleanup_fd = _safe_directory(self.directory, create=False)
                journal_name = self._name(identifier, "jsonl")
                journal_empty = True
                try:
                    journal_fd = os.open(
                        journal_name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                        dir_fd=cleanup_fd,
                    )
                except FileNotFoundError:
                    pass
                else:
                    try:
                        journal_info = os.fstat(journal_fd)
                        journal_empty = stat.S_ISREG(journal_info.st_mode) and journal_info.st_size == 0
                    finally:
                        os.close(journal_fd)
                if journal_empty:
                    for filename in (journal_name, self._name(identifier, "json")):
                        try:
                            os.unlink(filename, dir_fd=cleanup_fd)
                        except FileNotFoundError:
                            pass
                    os.fsync(cleanup_fd)
            except Exception as cleanup_exc:
                if hasattr(exc, "add_note"):
                    exc.add_note(f"local operation submission rollback also failed: {cleanup_exc}")
            finally:
                if cleanup_fd >= 0:
                    os.close(cleanup_fd)
            raise
        return identifier

    def definition(self, operation_id: str) -> dict[str, Any]:
        name = self._name(operation_id, "json")
        directory_fd = _safe_directory(self.directory, create=False)
        try:
            fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_size > MAX_DEFINITION_BYTES:
                    raise LocalOperationError("operation definition permissions or size are unsafe")
                raw = os.read(fd, MAX_DEFINITION_BYTES + 1)
            finally:
                os.close(fd)
        except OSError as exc:
            raise LocalOperationError(f"cannot read operation definition: {exc}") from exc
        finally:
            os.close(directory_fd)
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs_no_duplicates)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise LocalOperationError("operation definition is invalid JSON") from exc
        return validate_definition(value)

    def events(self, operation_id: str) -> list[dict[str, Any]]:
        """Read a consistent journal snapshot while excluding concurrent appenders."""
        return self._read_events(operation_id, lock=True)

    def _read_events(self, operation_id: str, *, lock: bool) -> list[dict[str, Any]]:
        name = self._name(operation_id, "jsonl")
        directory_fd = _safe_directory(self.directory, create=False)
        try:
            try:
                fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
            except FileNotFoundError:
                return []
            try:
                if lock:
                    fcntl.flock(fd, fcntl.LOCK_SH)
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_size > MAX_JOURNAL_BYTES:
                    raise LocalOperationError("operation journal permissions or size are unsafe")
                chunks, remaining = [], info.st_size
                while remaining:
                    part = os.read(fd, min(1024 * 1024, remaining))
                    if not part:
                        raise LocalOperationError("operation journal was truncated while reading")
                    chunks.append(part)
                    remaining -= len(part)
                raw = b"".join(chunks)
            finally:
                os.close(fd)
        finally:
            os.close(directory_fd)
        if raw and not raw.endswith(b"\n"):
            raise LocalOperationError("operation journal ends with an incomplete event")
        result, previous = [], ZERO_HASH
        for sequence, line in enumerate(raw.splitlines(), 1):
            if not line or len(line) > MAX_EVENT_BYTES:
                raise LocalOperationError("operation journal contains an empty or oversized event")
            try:
                event = json.loads(line.decode("utf-8"), object_pairs_hook=_pairs_no_duplicates)
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise LocalOperationError(f"operation event {sequence} is invalid JSON") from exc
            if (not isinstance(event, dict) or event.get("sequence") != sequence
                    or event.get("previous_hash") != previous or event.get("operation_id") != operation_id):
                raise LocalOperationError(f"operation journal chain is broken at event {sequence}")
            digest = event.pop("event_hash", None)
            if hashlib.sha256(_canonical(event)).hexdigest() != digest:
                raise LocalOperationError(f"operation event hash mismatch at event {sequence}")
            event["event_hash"] = digest
            previous = digest
            result.append(event)
        return result

    def append(self, operation_id: str, state: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
        if state not in set(TRANSITIONS) | TERMINAL_STATES | {"progress"}:
            raise LocalOperationError("unsupported operation state")
        name = self._name(operation_id, "jsonl")
        self.definition(operation_id)
        directory_fd = _safe_directory(self.directory, create=False)
        try:
            fd = os.open(name, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                         0o600, dir_fd=directory_fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    raise LocalOperationError("operation journal permissions or ownership are unsafe")
                history = self._read_events(operation_id, lock=False)
                current = next((item["state"] for item in reversed(history) if item["state"] != "progress"), None)
                if current is None:
                    if state != "queued":
                        raise LocalOperationError("first operation event must be queued")
                elif state == "progress":
                    if current != "running":
                        raise LocalOperationError("progress is only valid while an operation is running")
                elif state not in TRANSITIONS.get(current, set()):
                    raise LocalOperationError(f"invalid operation transition: {current} -> {state}")
                payload_details = details or {}
                if not isinstance(payload_details, dict):
                    raise LocalOperationError("event details must be an object")
                event = {
                    "schema_version": SCHEMA_VERSION, "operation_id": operation_id,
                    "sequence": len(history) + 1, "timestamp": _timestamp(),
                    "state": state, "details": payload_details,
                    "previous_hash": history[-1]["event_hash"] if history else ZERO_HASH,
                }
                event["event_hash"] = hashlib.sha256(_canonical(event)).hexdigest()
                encoded = _canonical(event) + b"\n"
                if len(encoded) > MAX_EVENT_BYTES or info.st_size + len(encoded) > MAX_JOURNAL_BYTES:
                    raise LocalOperationError("operation journal size limit exceeded")
                try:
                    view = memoryview(encoded)
                    while view:
                        written = os.write(fd, view)
                        if written <= 0:
                            raise LocalOperationError("short write while appending operation event")
                        view = view[written:]
                    os.fsync(fd)
                    os.fsync(directory_fd)
                except Exception as exc:
                    try:
                        os.ftruncate(fd, info.st_size)
                        os.fsync(fd)
                        os.fsync(directory_fd)
                    except OSError as rollback_exc:
                        if hasattr(exc, "add_note"):
                            exc.add_note(f"operation journal append rollback also failed: {rollback_exc}")
                    raise
                return event
            finally:
                os.close(fd)
        except LocalOperationError:
            raise
        except OSError as exc:
            raise LocalOperationError(f"cannot append operation event: {exc}") from exc
        finally:
            os.close(directory_fd)

    def list(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Return recent durable jobs without trusting directory entry types."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise LocalOperationError("operation list limit must be between 1 and 500")
        directory_fd = _safe_directory(self.directory, create=False)
        try:
            names = sorted(
                entry.name for entry in os.scandir(directory_fd)
                if re.fullmatch(r"[0-9a-f-]{36}\.json", entry.name)
            )
        finally:
            os.close(directory_fd)
        reports, inspection_errors = self._read_list_entries(names)
        if inspection_errors:
            raise LocalOperationError(
                f"{len(inspection_errors)} local operation record(s) require inspection"
            )
        reports.sort(
            key=lambda item: str((item.get("events") or [{}])[-1].get("timestamp") or ""),
            reverse=True,
        )
        return reports[:limit]

    def list_with_errors(
        self, *, limit: int = 100,
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Return readable jobs and explicit, bounded diagnostics for unreadable entries."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise LocalOperationError("operation list limit must be between 1 and 500")
        directory_fd = _safe_directory(self.directory, create=False)
        try:
            names = sorted(
                entry.name for entry in os.scandir(directory_fd)
                if re.fullmatch(r"[0-9a-f-]{36}\.json", entry.name)
            )
        finally:
            os.close(directory_fd)
        reports, inspection_errors = self._read_list_entries(names)
        reports.sort(
            key=lambda item: str((item.get("events") or [{}])[-1].get("timestamp") or ""),
            reverse=True,
        )
        return reports[:limit], inspection_errors[:500]

    def _read_list_entries(
        self, names: list[str],
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        reports, inspection_errors = [], []
        for name in names:
            operation_id = name[:-5]
            try:
                reports.append(self.status(operation_id))
            except LocalOperationError:
                inspection_errors.append({
                    "operation_id": operation_id, "diagnostic_category": "integrity",
                })
            except OSError:
                inspection_errors.append({
                    "operation_id": operation_id, "diagnostic_category": "filesystem",
                })
        return reports, inspection_errors

    def operation_ids(self) -> list[str]:
        """Enumerate every job definition without parsing its event journal."""
        directory_fd = _safe_directory(self.directory, create=False)
        try:
            names = sorted(
                (entry.name for entry in os.scandir(directory_fd)
                 if re.fullmatch(r"[0-9a-f-]{36}\.json", entry.name)),
                reverse=True,
            )
        finally:
            os.close(directory_fd)
        return [name[:-5] for name in names]

    def list_all(self) -> list[dict[str, Any]]:
        """Return every durable job; recovery must never be limited to recent history."""
        return [self.status(operation_id) for operation_id in self.operation_ids()]

    def status(self, operation_id: str) -> dict[str, Any]:
        definition = self.definition(operation_id)
        history = self.events(operation_id)
        if not history:
            raise LocalOperationError("operation has no state history")
        current_state = next((item["state"] for item in reversed(history) if item["state"] != "progress"), None)
        return {"operation_id": operation_id, "action": definition["action"],
                "state": current_state, "events": history}

    def mark_interrupted(self, operation_id: str, reason: str = "worker exited; operation was not resumed") -> dict[str, Any]:
        history = self.events(operation_id)
        if not history:
            raise LocalOperationError("operation has no state history")
        current_event = next(
            (event for event in reversed(history) if event["state"] != "progress"),
            None,
        )
        if current_event is None:
            raise LocalOperationError("operation has no state history")
        current = current_event["state"]
        if current in TERMINAL_STATES:
            return current_event
        return self.append(operation_id, "interrupted", {"reason": reason[:512]})
