"""Loopback HTTP admission gate for unattended PXE boots.

The admission ledger counts reported MAC addresses for operational selection and limits.
"""
from __future__ import annotations

import argparse
import fcntl
import http.server
import ipaddress
import json
import math
import os
import re
import stat
import tempfile
import time
import uuid
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit


_MAC_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number: {value}")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate admission state field")
        result[key] = value
    return result


def _valid_coordinator_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return address.version == 4 and not (
        address.is_unspecified or address.is_loopback or address.is_multicast
    )


class PXEAdmissionError(RuntimeError):
    """The PXE admission ledger is invalid or unavailable."""


class PXEAdmission:
    def __init__(
        self,
        state_path: str,
        *,
        boot_url_prefix: str,
        boot_script_path: str,
        max_clients: int | None,
        max_duration_seconds: int | None,
        clock: Callable[[], float] = time.monotonic,
        http_root: str = "/srv/feclora/http",
        report_log_path: str = "/var/lib/feclora/pxe/remote-reports.jsonl",
        active: bool = True,
    ) -> None:
        self.state_path = Path(state_path)
        self.lock_path = self.state_path.with_suffix(".lock")
        self.boot_url_prefix = self._validate_url(boot_url_prefix)
        self.boot_script_path = Path(boot_script_path)
        self.max_clients = self._positive(max_clients, "max_clients")
        self.max_duration_seconds = self._positive(max_duration_seconds, "max_duration_seconds")
        self.clock = clock
        self.http_root = Path(http_root)
        self.report_log_path = Path(report_log_path)
        self.initially_active = bool(active)
        self.state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            directory_info = self.state_path.parent.lstat()
        except OSError as exc:
            raise PXEAdmissionError("PXE admission state directory is unavailable") from exc
        if (not stat.S_ISDIR(directory_info.st_mode) or stat.S_ISLNK(directory_info.st_mode)
                or directory_info.st_uid != os.geteuid() or directory_info.st_mode & 0o077):
            raise PXEAdmissionError("PXE admission state directory must be private and owned by the service user")
        self._initialize()

    @staticmethod
    def _positive(value: int | None, label: str) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise PXEAdmissionError(f"{label} must be a positive integer or null")
        return value

    @staticmethod
    def _validate_url(value: str) -> str:
        try:
            parsed = urlsplit(value)
            address = ipaddress.ip_address(parsed.hostname or "")
            port = parsed.port
        except (ValueError, TypeError) as exc:
            raise PXEAdmissionError("PXE boot URL prefix must be an HTTP IPv4 URL") from exc
        if (parsed.scheme != "http" or address.version != 4 or address.is_unspecified
                or address.is_loopback or address.is_multicast or port is None
                or not 1 <= port <= 65535
                or parsed.path != "/pxe/boot/" or parsed.query or parsed.fragment
                or parsed.username or parsed.password):
            raise PXEAdmissionError("PXE boot URL prefix is invalid")
        return value

    def _locked(self) -> int:
        try:
            fd = os.open(
                self.lock_path,
                os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                0o600,
            )
        except OSError as exc:
            raise PXEAdmissionError("PXE admission lock is unavailable or unsafe") from exc
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            os.close(fd)
            raise PXEAdmissionError("PXE admission lock file is unsafe")
        return fd

    def _initialize(self) -> None:
        fd = self._locked()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                self.state_path.lstat()
            except FileNotFoundError:
                self._write({"schema_version": 4, "started_at": self.clock(), "macs": [], "active": self.initially_active, "job_id": None, "admission_mode": "unattended", "coordinator_address": None, "coordinator_port": None, "max_clients": self.max_clients, "max_duration_seconds": self.max_duration_seconds})
            else:
                self._read()
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _read(self) -> dict:
        try:
            fd = os.open(
                self.state_path,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
            )
        except FileNotFoundError:
            return {"schema_version": 4, "started_at": self.clock(), "macs": [], "active": self.initially_active, "job_id": None, "admission_mode": "unattended", "coordinator_address": None, "coordinator_port": None, "max_clients": self.max_clients, "max_duration_seconds": self.max_duration_seconds}
        except OSError as exc:
            raise PXEAdmissionError("PXE admission state file is unavailable or unsafe") from exc
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 65536):
                raise PXEAdmissionError("PXE admission state file is unsafe")
            raw = bytearray()
            while len(raw) <= 65536:
                chunk = os.read(fd, min(8192, 65537 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
            if len(raw) > 65536:
                raise PXEAdmissionError("PXE admission state file exceeds the size limit")
        finally:
            os.close(fd)
        try:
            state = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json_object,
                               parse_constant=_reject_json_constant)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise PXEAdmissionError("PXE admission state file is unreadable") from exc
        valid_job_id = state.get("job_id") is None if isinstance(state, dict) else False
        if isinstance(state, dict) and state.get("job_id") is not None:
            try:
                valid_job_id = (
                    isinstance(state["job_id"], str)
                    and str(uuid.UUID(state["job_id"])) == state["job_id"]
                )
            except (ValueError, TypeError, AttributeError):
                valid_job_id = False
        if (not isinstance(state, dict) or set(state) != {"schema_version", "started_at", "macs", "active", "job_id", "admission_mode", "coordinator_address", "coordinator_port", "max_clients", "max_duration_seconds"}
                or state["schema_version"] != 4 or isinstance(state["schema_version"], bool)
                or isinstance(state["started_at"], bool)
                or not isinstance(state["started_at"], (int, float))
                or not math.isfinite(state["started_at"])
                or not isinstance(state["macs"], list) or len(state["macs"]) > 4096
                or any(not isinstance(mac, str) or not _MAC_RE.fullmatch(mac)
                       or mac != mac.lower() for mac in state["macs"])
                or len(set(state["macs"])) != len(state["macs"])
                or not isinstance(state["active"], bool)
                or not valid_job_id
                or state["admission_mode"] not in {"interactive", "unattended"}
                or (state["coordinator_address"] is not None and (
                    not isinstance(state["coordinator_address"], str)
                    or not _valid_coordinator_address(state["coordinator_address"])
                ))
                or (state["coordinator_port"] is not None and (
                    isinstance(state["coordinator_port"], bool)
                    or not isinstance(state["coordinator_port"], int)
                    or not 1024 <= state["coordinator_port"] <= 65535
                ))
                or ((state["coordinator_address"] is None) != (state["coordinator_port"] is None))
                or (state["max_clients"] is not None and (
                    isinstance(state["max_clients"], bool)
                    or not isinstance(state["max_clients"], int)
                    or state["max_clients"] < 1
                ))
                or (state["max_duration_seconds"] is not None and (
                    isinstance(state["max_duration_seconds"], bool)
                    or not isinstance(state["max_duration_seconds"], int)
                    or state["max_duration_seconds"] < 1
                ))):
            raise PXEAdmissionError("PXE admission state file has an invalid schema")
        return state

    def _write(self, state: dict) -> None:
        fd, temporary = tempfile.mkstemp(prefix=".admission.", dir=self.state_path.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(state, stream, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.state_path)
            directory_fd = os.open(self.state_path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    def _within_time_limit(self, state: dict) -> bool:
        elapsed = max(0.0, self.clock() - float(state["started_at"]))
        limit = state["max_duration_seconds"]
        return limit is None or elapsed < limit

    def admit(self, mac: str) -> tuple[bool, str]:
        if not isinstance(mac, str) or not _MAC_RE.fullmatch(mac):
            return False, "invalid client MAC address"
        normalized = mac.lower()
        fd = self._locked()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            state = self._read()
            known = normalized in state["macs"]
            # Retries from an enrolled client remain valid after admission closes.
            # Only a previously unseen MAC is subject to the time and count limits.
            if known:
                return True, "already registered"
            if not state["active"]:
                return False, "no active deployment is accepting PXE clients"
            if not self._within_time_limit(state):
                return False, "PXE serving time limit has elapsed"
            if state["max_clients"] is not None and len(state["macs"]) >= state["max_clients"]:
                return False, "PXE client limit has been reached"
            state["macs"].append(normalized)
            self._write(state)
            return True, "registered"
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def start_job(
        self, job_id: str, admission_mode: str, *,
        coordinator_address: str | None = None, coordinator_port: int | None = None,
    ) -> None:
        """Open a fresh PXE admission window for one validated DeploymentJob."""
        try:
            canonical = str(uuid.UUID(job_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise PXEAdmissionError("PXE admission job ID must be a UUID") from exc
        if canonical != job_id or admission_mode not in {"interactive", "unattended"}:
            raise PXEAdmissionError("PXE admission job identity or mode is invalid")
        if coordinator_address is not None and not _valid_coordinator_address(coordinator_address):
            raise PXEAdmissionError("PXE coordinator address must be usable unicast IPv4")
        if coordinator_port is not None and (
            isinstance(coordinator_port, bool) or not isinstance(coordinator_port, int)
            or not 1024 <= coordinator_port <= 65535
        ):
            raise PXEAdmissionError("PXE coordinator port must be between 1024 and 65535")
        if admission_mode == "interactive" and (coordinator_address is None or coordinator_port is None):
            raise PXEAdmissionError("interactive PXE admission requires the coordinator address and port")
        if (coordinator_address is None) != (coordinator_port is None):
            raise PXEAdmissionError("PXE coordinator address and port must be supplied together")
        fd = self._locked()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            state = self._read()
            if state["active"] and state["job_id"] == canonical:
                return
            state.update({
                "started_at": self.clock(), "macs": [], "active": True,
                "job_id": canonical, "admission_mode": admission_mode,
                "coordinator_address": coordinator_address,
                "coordinator_port": coordinator_port,
                "max_clients": self.max_clients,
                "max_duration_seconds": self.max_duration_seconds,
            })
            self._write(state)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def interactive_boot_script(self, client_mac: str) -> bytes:
        """Render the active interactive job's explicit Live kernel handoff."""
        fd = self._locked()
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            state = self._read()
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        if (state["job_id"] is None or state["admission_mode"] != "interactive"
                or not state["coordinator_address"] or not state["coordinator_port"]
                or not isinstance(client_mac, str) or not _MAC_RE.fullmatch(client_mac)):
            raise PXEAdmissionError("there is no active interactive PXE job endpoint or valid client MAC")
        parsed = urlsplit(self.boot_url_prefix)
        live_base = f"http://{parsed.hostname}:{parsed.port}/live"
        job_id = state["job_id"]
        address = state["coordinator_address"]
        port = state["coordinator_port"]
        script = (
            "#!ipxe\n"
            f"kernel {live_base}/vmlinuz root=live:{live_base}/squashfs.img ro rd.live.image "
            "ip=dhcp rd.neednet=1 feclora.pxe_mode=interactive "
            f"feclora.pxe_job_id={job_id} feclora.pxe_coordinator_address={address} "
            f"feclora.pxe_coordinator_port={port} feclora.pxe_client_mac={client_mac.lower()}\n"
            f"initrd {live_base}/initrd.img\nboot\n"
        )
        return script.encode("ascii")

    def stop_job(self, job_id: str) -> None:
        """Stop new PXE admissions without invalidating already enrolled Clients."""
        fd = self._locked()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            state = self._read()
            if state["job_id"] != job_id:
                return
            state["active"] = False
            self._write(state)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def is_admitted(self, mac: str) -> bool:
        if not isinstance(mac, str) or not _MAC_RE.fullmatch(mac):
            return False
        fd = self._locked()
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            state = self._read()
            # Admission closure applies only to new clients. A client already
            # registered remains authorized to report and finish its restore.
            return mac.lower() in state["macs"]
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def boot_script(self) -> bytes:
        """Read the configured boot script through a pinned, non-symlink file descriptor."""
        try:
            fd = os.open(
                self.boot_script_path,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
            )
        except OSError as exc:
            raise PXEAdmissionError(f"unattended PXE boot script is unavailable or unsafe: {exc}") from exc
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o022 or info.st_size > 8192):
                raise PXEAdmissionError("unattended PXE boot script is unsafe")
            chunks = bytearray()
            while len(chunks) <= 8192:
                chunk = os.read(fd, min(4096, 8193 - len(chunks)))
                if not chunk:
                    break
                chunks.extend(chunk)
            if len(chunks) > 8192:
                raise PXEAdmissionError("unattended PXE boot script exceeds the 8 KiB limit")
            return bytes(chunks)
        except OSError as exc:
            raise PXEAdmissionError(f"cannot read unattended PXE boot script: {exc}") from exc
        finally:
            os.close(fd)

    def record_report(self, job_id: str, mac: str, event: dict) -> bool:
        """Persist one bounded client-asserted event; return False for duplicates."""
        try:
            canonical = str(uuid.UUID(job_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise PXEAdmissionError("report job ID must be a UUID") from exc
        if canonical != job_id or not self.is_admitted(mac):
            raise PXEAdmissionError("PXE client is not admitted for this report")
        allowed = {"event_id", "operation_id", "operation", "timestamp", "status",
                   "target", "image_id", "bytes_done", "bytes_total", "error_type", "error"}
        if not isinstance(event, dict) or set(event) - allowed or not {
            "event_id", "operation_id", "operation", "timestamp", "status",
            "target", "image_id"
        }.issubset(event):
            raise PXEAdmissionError("PXE report event has an invalid schema")
        try:
            event_id = str(uuid.UUID(event["event_id"]))
            operation_id = str(uuid.UUID(event["operation_id"]))
        except (ValueError, TypeError, AttributeError) as exc:
            raise PXEAdmissionError("PXE report event identifiers must be UUIDs") from exc
        if event_id != event["event_id"] or operation_id != event["operation_id"]:
            raise PXEAdmissionError("PXE report event identifiers must be canonical UUIDs")
        if (event["operation"] != "restore_disk"
                or not isinstance(event["status"], str)
                or event["status"] not in {"started", "progress", "completed", "failed", "cancelled"}
                or not isinstance(event["timestamp"], str) or len(event["timestamp"]) > 40
                or not isinstance(event["target"], str) or len(event["target"]) > 256
                or not isinstance(event["image_id"], str) or len(event["image_id"]) > 128):
            raise PXEAdmissionError("PXE report event fields are invalid")
        for key in ("bytes_done", "bytes_total"):
            value = event.get(key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)
                                      or value < 0 or value > 2**63 - 1):
                raise PXEAdmissionError(key + " must be a non-negative integer or null")
        for key in ("error_type", "error"):
            value = event.get(key)
            if value is not None and (not isinstance(value, str) or len(value) > 512):
                raise PXEAdmissionError(key + " must be text under 513 characters")
        path = self.report_log_path
        directory = path.parent
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory_info = directory.lstat()
        if (not stat.S_ISDIR(directory_info.st_mode) or stat.S_ISLNK(directory_info.st_mode)
                or directory_info.st_uid != os.geteuid() or directory_info.st_mode & 0o077):
            raise PXEAdmissionError("PXE report journal directory is unsafe")
        lock_path = path.with_suffix(".lock")
        lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            lock_info = os.fstat(lock_fd)
            if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.geteuid()
                    or lock_info.st_mode & 0o077):
                raise PXEAdmissionError("PXE report lock file is unsafe")
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                existing = path.lstat()
            except FileNotFoundError:
                existing = None
            known_started = False
            last_status = None
            last_bytes_done = None
            last_bytes_total = None
            if existing is not None:
                if (not stat.S_ISREG(existing.st_mode) or stat.S_ISLNK(existing.st_mode)
                        or existing.st_uid != os.geteuid() or existing.st_mode & 0o077
                        or existing.st_size > 8 * 1024 * 1024):
                    raise PXEAdmissionError("PXE report journal is unsafe or exceeds 8 MiB")
                with path.open("r", encoding="utf-8") as stream:
                    for line_number, line in enumerate(stream, start=1):
                        try:
                            previous = json.loads(line)
                        except json.JSONDecodeError as exc:
                            raise PXEAdmissionError(
                                f"PXE report journal contains invalid JSON at line {line_number}"
                            ) from exc
                        if not isinstance(previous, dict):
                            raise PXEAdmissionError(
                                f"PXE report journal contains an invalid record at line {line_number}"
                            )
                        if previous.get("event_id") == event_id:
                            same_report = (
                                previous.get("job_id") == canonical
                                and previous.get("client_mac") == mac.lower()
                                and all(previous.get(key) == value for key, value in event.items())
                            )
                            if same_report:
                                return False
                            raise PXEAdmissionError("PXE report event ID was reused for a different report")
                        if (previous.get("job_id") == canonical
                                and previous.get("operation_id") == operation_id
                                and previous.get("client_mac") == mac.lower()):
                            known_started = True
                            last_status = previous.get("status")
                            if last_status == "progress":
                                last_bytes_done = previous.get("bytes_done")
                                last_bytes_total = previous.get("bytes_total")
            if event["status"] == "started":
                if known_started:
                    raise PXEAdmissionError("PXE restore operation already has a start event")
            elif not known_started:
                raise PXEAdmissionError("PXE restore report has no previously received start event")
            elif last_status in {"completed", "failed", "cancelled"}:
                raise PXEAdmissionError("PXE restore operation already has a terminal report")
            if event["status"] == "progress":
                done = event.get("bytes_done")
                total = event.get("bytes_total")
                if total is not None and done is not None and done > total:
                    raise PXEAdmissionError("PXE progress bytes_done cannot exceed bytes_total")
                if last_bytes_done is not None and done is not None and done < last_bytes_done:
                    raise PXEAdmissionError("PXE progress byte count cannot move backwards")
                if (last_bytes_total is not None and total is not None
                        and total != last_bytes_total):
                    raise PXEAdmissionError("PXE progress total cannot change during an operation")
            if event["status"] in {"completed", "failed", "cancelled"} and last_status is None:
                raise PXEAdmissionError("PXE terminal report requires a started operation")
            if event["status"] == "started":
                answer = self.http_root / "answers" / canonical / "answer.json"
                try:
                    info = answer.lstat()
                except OSError as exc:
                    raise PXEAdmissionError("new PXE restore reports require a currently published answer") from exc
                if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                        or info.st_uid != os.geteuid() or info.st_mode & 0o022
                        or info.st_size > 65536):
                    raise PXEAdmissionError("published PXE answer is unsafe")
                try:
                    document = json.loads(answer.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                    raise PXEAdmissionError("published PXE answer cannot be parsed for report authorization") from exc
                if (not isinstance(document, dict)
                        or isinstance(document.get("schema_version"), bool)
                        or document.get("schema_version") != 2
                        or document.get("boot_method") != "pxe"
                        or document.get("admission_mode") != "unattended"
                        or document.get("authorized_clients") != []
                        or "target_bindings" in document):
                    raise PXEAdmissionError("published PXE answer has an invalid dynamic-admission schema or boot method")
            elif not known_started:
                raise PXEAdmissionError("PXE restore report has no previously received start event")
            record = {
                **event, "event_id": event_id, "operation_id": operation_id,
                "job_id": canonical, "client_mac": mac.lower(),
                "received_at": time.time(),
            }
            payload = (json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
            current_size = existing.st_size if existing is not None else 0
            if current_size + len(payload) > 8 * 1024 * 1024:
                raise PXEAdmissionError("PXE report journal has reached its 8 MiB retention limit")
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT
                         | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                metadata = os.fstat(fd)
                if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
                        or metadata.st_nlink != 1):
                    raise PXEAdmissionError("PXE report journal file is unsafe")
                if metadata.st_size + len(payload) > 8 * 1024 * 1024:
                    raise PXEAdmissionError("PXE report journal has reached its 8 MiB retention limit")
                os.fchmod(fd, 0o600)
                try:
                    view = memoryview(payload)
                    while view:
                        count = os.write(fd, view)
                        if count <= 0:
                            raise PXEAdmissionError("short write to PXE report journal")
                        view = view[count:]
                    os.fsync(fd)
                except Exception as exc:
                    try:
                        os.ftruncate(fd, metadata.st_size)
                        os.fsync(fd)
                    except OSError as rollback_exc:
                        if hasattr(exc, "add_note"):
                            exc.add_note(f"PXE report journal rollback also failed: {rollback_exc}")
                    if isinstance(exc, OSError):
                        raise PXEAdmissionError(f"cannot append PXE report journal: {exc}") from exc
                    raise
            finally:
                os.close(fd)
            return True
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def status(self) -> dict:
        fd = self._locked()
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            state = self._read()
            elapsed = max(0.0, self.clock() - float(state["started_at"]))
            return {
                "clients_served": len(state["macs"]),
                "max_clients": state["max_clients"],
                "elapsed_seconds": int(elapsed),
                "max_duration_seconds": state["max_duration_seconds"],
                "accepting": state["active"] and self._within_time_limit(state) and (
                    state["max_clients"] is None or len(state["macs"]) < state["max_clients"]
                ),
                "active": state["active"],
                "job_id": state["job_id"],
                "admission_mode": state["admission_mode"],
                "coordinator_address": state["coordinator_address"],
                "coordinator_port": state["coordinator_port"],
            }
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


class _Handler(http.server.BaseHTTPRequestHandler):
    admission: PXEAdmission
    server_version = "FecloraPXEAdmission/1"

    def _reply(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        prefix, _, job_id = path.rpartition("/")
        if prefix != "/pxe/report":
            self._reply(404, b"not found\n")
            return
        declared = self.headers.get("Content-Length")
        try:
            length = int(declared) if declared is not None else -1
        except ValueError:
            length = -1
        if length < 1 or length > 16384:
            self._reply(413, b"invalid report size\n")
            return
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(value, dict) or set(value) != {"client_mac", "event"}:
                raise PXEAdmissionError("report body must contain client_mac and event")
            if not isinstance(value["client_mac"], str) or not _MAC_RE.fullmatch(value["client_mac"]):
                raise PXEAdmissionError("report client MAC is invalid")
            created = self.admission.record_report(job_id, value["client_mac"], value["event"])
        except (UnicodeError, json.JSONDecodeError, PXEAdmissionError, OSError) as exc:
            self._reply(400, (str(exc)[:512] + "\n").encode("utf-8"))
            return
        self._reply(200, b"recorded\n" if created else b"duplicate\n")

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/pxe/status":
            body = json.dumps(self.admission.status(), sort_keys=True).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        prefix, _, mac = path.rpartition("/")
        if prefix == "/pxe/admit":
            status = self.admission.status()
            if not status["active"] and not self.admission.is_admitted(mac):
                interactive_url = self.admission.boot_url_prefix.replace("/pxe/boot/", "/interactive.ipxe")
                self._reply(200, ("#!ipxe\nchain " + interactive_url + "\n").encode())
                return
            allowed, reason = self.admission.admit(mac)
            if not allowed:
                body = ("#!ipxe\necho PXE admission denied: " + reason.replace("\n", " ") + "\n").encode()
                self._reply(403, body)
                return
            if status["admission_mode"] == "interactive":
                try:
                    body = self.admission.interactive_boot_script(mac)
                except PXEAdmissionError:
                    self._reply(503, b"interactive PXE job endpoint is unavailable\n")
                    return
            else:
                body = ("#!ipxe\nchain " + self.admission.boot_url_prefix + mac.lower() + "\n").encode()
            self._reply(200, body)
            return
        if prefix == "/pxe/boot":
            if not self.admission.is_admitted(mac):
                self._reply(403, b"PXE client has not been admitted for this deployment job\n")
                return
            try:
                body = self.admission.boot_script()
            except PXEAdmissionError:
                self._reply(503, b"PXE unattended boot script is unavailable\n")
                return
            self._reply(200, body)
            return
        self._reply(404, b"not found\n")

    def log_message(self, _format: str, *_args: object) -> None:
        return


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", required=True)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--boot-url-prefix", required=True)
    parser.add_argument("--boot-script", required=True)
    parser.add_argument("--max-clients", type=int)
    parser.add_argument("--max-duration-seconds", type=int)
    parser.add_argument("--inactive", action="store_true")
    args = parser.parse_args()
    if args.bind != "127.0.0.1" or not 1 <= args.port <= 65535:
        parser.error("admission service must bind to loopback and a valid TCP port")
    admission = PXEAdmission(
        args.state, boot_url_prefix=args.boot_url_prefix,
        boot_script_path=args.boot_script,
        max_clients=args.max_clients,
        max_duration_seconds=args.max_duration_seconds,
        active=not args.inactive,
    )
    handler = type("PXEAdmissionHandler", (_Handler,), {"admission": admission})
    server = http.server.ThreadingHTTPServer((args.bind, args.port), handler)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
