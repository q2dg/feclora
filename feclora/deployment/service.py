"""Persistent, single-job Server deployment service for the GTK operator interface.

The service reuses the plain TCP control plane, coordinator, journal and
image-transfer engines. It never resumes an interrupted job after process loss.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import ipaddress
import os
import re
import signal
import socket
import stat
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from feclora.deployment.control import DeploymentControlServer
from feclora.deployment.coordinator import ClientState, DeploymentCoordinator, JobState
from feclora.deployment.job import DeploymentJob
from feclora.deployment.journal import DeploymentJournal
from feclora.deployment.local_control import LocalControlServer
from feclora.deployment.multicast_runtime import udpcast_config_for_job
from feclora.deployment.runtime_config import load_server_runtime_config
from feclora.network.firewall import PXEFirewall
from feclora.network.pxe_service import PXEServiceManager


RUNTIME_DIRECTORY = Path("/run/feclora")
IPC_SOCKET = RUNTIME_DIRECTORY / "deployment.sock"
LOCK_FILE = RUNTIME_DIRECTORY / "deployment.lock"
FIREWALL_STATE = RUNTIME_DIRECTORY / "deployment-firewall.json"
JOURNAL_DIRECTORY = Path("/var/lib/feclora/deployments")
CONFIG_FILE = "/etc/feclora/deployment-server.json"


def _pxe_boot_url_prefix() -> str:
    """Read the actual Caddy boot endpoint from the active dnsmasq profile."""
    path = RUNTIME_DIRECTORY / "pxe" / "dnsmasq.conf"
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise DeploymentServiceError("active PXE dnsmasq configuration is unsafe")
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DeploymentServiceError(f"cannot read active PXE boot endpoint: {exc}") from exc
    matches = []
    for line in content.splitlines():
        if line.startswith("dhcp-boot=tag:ipxe,"):
            candidate = line.partition(",")[2]
            parsed = urlsplit(candidate)
            try:
                address = ipaddress.ip_address(parsed.hostname or "")
                port = parsed.port
            except ValueError as exc:
                raise DeploymentServiceError("active PXE HTTP boot endpoint is invalid") from exc
            if (parsed.scheme != "http" or address.version != 4 or address.is_unspecified
                    or address.is_loopback or address.is_multicast or port is None
                    or not 1 <= port <= 65535 or parsed.path != "/boot.ipxe"
                    or parsed.query or parsed.fragment or parsed.username or parsed.password):
                raise DeploymentServiceError("active PXE HTTP boot endpoint is invalid")
            matches.append(f"http://{address}:{port}/pxe/boot/")
    if len(matches) != 1:
        raise DeploymentServiceError("active PXE profile does not expose exactly one iPXE HTTP endpoint")
    return matches[0]


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate firewall state field")
        result[key] = value
    return result


def _acquire_recovery_lock() -> int:
    runtime_info = os.lstat(RUNTIME_DIRECTORY)
    if (not stat.S_ISDIR(runtime_info.st_mode) or stat.S_ISLNK(runtime_info.st_mode)
            or runtime_info.st_uid != 0 or runtime_info.st_mode & 0o022):
        raise DeploymentServiceError("runtime directory is unsafe during recovery")
    fd = os.open(
        LOCK_FILE,
        os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or info.st_nlink != 1 or info.st_mode & 0o077):
        os.close(fd)
        raise DeploymentServiceError("deployment service lock file is unsafe during recovery")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(fd)
        raise DeploymentServiceError("another deployment service is active; refusing runtime recovery") from exc
    return fd


def recover_stale_firewall_state(*, lock_held: bool = False) -> None:
    """Restore deployment-owned temporary firewalld rules after a crash."""
    try:
        initial = os.lstat(FIREWALL_STATE)
    except FileNotFoundError:
        return
    if (not stat.S_ISREG(initial.st_mode) or stat.S_ISLNK(initial.st_mode)
            or initial.st_uid != 0 or initial.st_mode & 0o077 or initial.st_size > 8192):
        raise DeploymentServiceError("stale deployment firewall state is unsafe")
    lock_fd = None
    try:
        if not lock_held:
            lock_fd = _acquire_recovery_lock()
        fd = os.open(FIREWALL_STATE, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                    or info.st_mode & 0o077 or info.st_size > 8192
                    or (info.st_dev, info.st_ino) != (initial.st_dev, initial.st_ino)):
                raise DeploymentServiceError("stale deployment firewall state changed during inspection")
            raw = os.read(fd, 8193)
        finally:
            os.close(fd)
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json_object)
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise DeploymentServiceError("stale deployment firewall state is unreadable") from exc
        if (not isinstance(value, dict)
                or set(value) != {"schema_version", "interface", "firewall", "opened_by_service", "added_ports", "added_protocols"}
                or value["schema_version"] != 1 or isinstance(value["schema_version"], bool)
                or not isinstance(value["interface"], str)
                or not isinstance(value["opened_by_service"], bool)
                or not isinstance(value["added_ports"], list)
                or any(
                    not isinstance(port, str)
                    or not re.fullmatch(r"(?:[1-9][0-9]{0,4})/(?:tcp|udp)", port)
                    or int(port.split("/", 1)[0]) > 65535
                    for port in value["added_ports"]
                )
                or not isinstance(value["added_protocols"], list)
                or any(not isinstance(protocol, str) or not re.fullmatch(r"[a-z0-9-]{1,32}", protocol)
                       for protocol in value["added_protocols"])):
            raise DeploymentServiceError("stale deployment firewall state has an invalid schema")
        recovery = PXEFirewall()
        try:
            recovery.adopt(value["interface"], value["firewall"])
            if value["opened_by_service"]:
                if value["added_ports"] or value["added_protocols"]:
                    raise DeploymentServiceError("owned firewall zone cannot also declare separately added rules")
                recovery.close(value["interface"])
            else:
                zone = value["firewall"]["zone"]
                current_ports = recovery._call([f"--zone={zone}", "--list-ports"], check=False)
                current_protocols = recovery._call([f"--zone={zone}", "--list-protocols"], check=False)
                if current_ports.returncode != 0 or current_protocols.returncode != 0:
                    raise DeploymentServiceError("cannot inspect current firewall rules for crash recovery")
                present_ports = set(current_ports.stdout.split())
                present_protocols = set(current_protocols.stdout.split())
                recovery.remove_ports(
                    value["interface"],
                    [port for port in value["added_ports"] if port in present_ports],
                )
                recovery.remove_protocols(
                    value["interface"],
                    [protocol for protocol in value["added_protocols"] if protocol in present_protocols],
                )
        except Exception as exc:
            raise DeploymentServiceError(f"cannot safely restore stale deployment firewall state: {exc}") from exc
        current = os.lstat(FIREWALL_STATE)
        if (current.st_dev, current.st_ino) != (initial.st_dev, initial.st_ino):
            raise DeploymentServiceError("stale deployment firewall state changed before cleanup")
        FIREWALL_STATE.unlink()
        directory_fd = os.open(RUNTIME_DIRECTORY, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


def recover_stale_ipc_socket(*, lock_held: bool = False) -> None:
    """Remove only a stale root-owned Feclora Unix socket after its service lock is free."""
    try:
        initial = os.lstat(IPC_SOCKET)
    except FileNotFoundError:
        return
    if (not stat.S_ISSOCK(initial.st_mode) or initial.st_uid != 0
            or initial.st_mode & 0o077):
        raise DeploymentServiceError("stale deployment IPC path is not a private root-owned Unix socket")
    lock_fd = None
    try:
        if not lock_held:
            lock_fd = _acquire_recovery_lock()
        current = os.lstat(IPC_SOCKET)
        if (not stat.S_ISSOCK(current.st_mode) or current.st_uid != 0
                or (current.st_dev, current.st_ino) != (initial.st_dev, initial.st_ino)):
            raise DeploymentServiceError("deployment IPC socket changed during stale-path inspection")
        IPC_SOCKET.unlink()
        directory_fd = os.open(RUNTIME_DIRECTORY, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


def recover_stale_runtime_artifacts(*, lock_held: bool = False) -> None:
    """Recover stale firewall and IPC artifacts while holding single-job ownership."""
    lock_fd = None
    try:
        if not lock_held:
            lock_fd = _acquire_recovery_lock()
        recover_stale_firewall_state(lock_held=True)
        recover_stale_ipc_socket(lock_held=True)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)



class DeploymentServiceError(RuntimeError):
    """Persistent deployment service could not start or execute safely."""


def _assert_repository_id_unambiguous(repository_id: str) -> None:
    """Reject IDs that resolve to both filesystem and S3 repository registries."""
    from feclora.storage.repository_manager import RemoteRepositoryManager
    try:
        if RemoteRepositoryManager().contains(repository_id):
            raise DeploymentServiceError(
                "repository ID is ambiguous: it exists in both filesystem and S3 repositories"
            )
    except DeploymentServiceError:
        raise
    except Exception as exc:
        raise DeploymentServiceError(
            f"cannot establish repository backend identity: {exc}"
        ) from exc


class DeploymentService:
    def __init__(self, job_id: str) -> None:
        try:
            canonical = str(UUID(job_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise DeploymentServiceError("job ID must be a canonical UUID") from exc
        if canonical != job_id:
            raise DeploymentServiceError("job ID must be a canonical lowercase UUID")
        self.job_id = canonical
        self.config = load_server_runtime_config(CONFIG_FILE)
        self.journal_path = JOURNAL_DIRECTORY / (canonical + ".jsonl")
        self.journal = DeploymentJournal.inspect(self.journal_path)
        report = self.journal.recovery_report()
        if report["job_id"] != canonical:
            raise DeploymentServiceError("journal identity does not match requested job")
        if report["job_state"] != "created" or report["interrupted"]:
            raise DeploymentServiceError(
                "job is not a fresh, unstarted definition; inspect and reconcile its journal instead of resuming it"
            )
        if report["clients"]:
            raise DeploymentServiceError(
                "journal already contains Client session history; this service will not recreate or resume sessions"
            )
        self.job = DeploymentJob.from_dict(report["job"])
        from feclora.network.interface_discovery import discover_interface_addresses
        if self.job.boot_method == "pxe" and self.job.network_interface == "auto":
            candidates = []
            for _index, name in socket.if_nameindex():
                try:
                    addresses = discover_interface_addresses(name)
                except Exception:
                    continue
                if self.config.bind_address in {item.address for item in addresses}:
                    candidates.append(name)
            if len(candidates) != 1:
                raise DeploymentServiceError(
                    "PXE deployment Server bind address must identify exactly one local interface"
                )
            self.server_interface = candidates[0]
        else:
            self.server_interface = self.job.network_interface
            if self.server_interface not in {name for _index, name in socket.if_nameindex()}:
                raise DeploymentServiceError("job network interface is no longer present")
            try:
                interface_addresses = discover_interface_addresses(self.server_interface)
            except Exception as exc:
                raise DeploymentServiceError(f"cannot validate the job's Server interface: {exc}") from exc
            if self.config.bind_address not in {item.address for item in interface_addresses}:
                raise DeploymentServiceError("configured Server bind address is not assigned to the job interface")
        self.repository_path = self.config.repository
        self._s3_repository_id = None
        self._s3_manager = None
        self._s3_object_repository = None
        self._http_temporary = None
        if self.job.operation == "save" and self.job.repository_id is None:
            raise DeploymentServiceError("remote save jobs require a Client-side repository_id")
        if self.job.repository_id is not None and self.job.operation != "save":
            from feclora.storage.s3_repository_manager import S3RepositoryManager
            s3_manager = S3RepositoryManager()
            if any(item["id"] == self.job.repository_id for item in s3_manager.list()):
                _assert_repository_id_unambiguous(self.job.repository_id)
                self._s3_repository_id = self.job.repository_id
                self._s3_manager = s3_manager
                definition = next(item for item in s3_manager.list() if item["id"] == self.job.repository_id)
                if self.job.operation == "save" and definition["read_only"]:
                    raise DeploymentServiceError("selected S3 repository is read-only and cannot receive captures")
            elif self.job.operation == "save":
                raise DeploymentServiceError("selected S3 capture repository no longer exists")
            elif self.job.operation == "restore":
                from feclora.storage.repository_manager import RemoteRepositoryManager
                try:
                    self.repository_path = RemoteRepositoryManager().resolve(
                        self.job.repository_id, write=False,
                    )
                except Exception as exc:
                    raise DeploymentServiceError(
                        f"selected image repository is not mounted and verified: {exc}"
                    ) from exc
        if self.job.operation == "restore" and self._s3_repository_id is None:
            self.manifest_path = str(Path(self.repository_path) / (self.job.image_id + ".manifest.json"))
        else:
            self.manifest_path = None

        self.coordinator = DeploymentCoordinator.from_journal(self.job, self.journal)
        self.firewall = PXEFirewall()
        # If PXE already owns this interface's temporary zone, adopt it so the
        # deployment listener adds/removes only its own TCP port.
        pxe_manager = PXEServiceManager(firewall=self.firewall)
        self._pxe_state = pxe_manager._read_state()
        if self._pxe_state is not None and self._pxe_state["interface"] == self.server_interface:
            self._base_firewall_ports = set(self._pxe_state["firewall"]["ports"])
            self._base_firewall_protocols = set(self._pxe_state["firewall"].get("protocols", []))
        else:
            self._base_firewall_ports = set()
            self._base_firewall_protocols = set()
        self._pxe_admission = None
        if self.job.boot_method == "pxe":
            if self._pxe_state is None or self._pxe_state["interface"] != self.server_interface:
                raise DeploymentServiceError("PXE deployment requires active PXE services on the coordinator interface")
            from feclora.network.pxe_admission import PXEAdmission
            try:
                self._pxe_admission = PXEAdmission(
                    str(RUNTIME_DIRECTORY / "pxe" / "admission.json"),
                    boot_url_prefix=_pxe_boot_url_prefix(),
                    boot_script_path="/srv/feclora/http/unattended-answer-boot.ipxe",
                    max_clients=self.job.max_clients,
                    max_duration_seconds=self.job.max_duration_seconds,
                )
            except Exception as exc:
                raise DeploymentServiceError(f"PXE admission ledger is unavailable: {exc}") from exc
        self.control = DeploymentControlServer(
            self.coordinator,
            firewall=self.firewall,
            interface=self.server_interface,
            progress_event_sink=self.journal,
            require_operation_passphrase=self.job.operation == "save",
            pxe_admission_check=(
                self._pxe_admission.is_admitted if self._pxe_admission is not None else None
            ),
        )
        self.ipc = LocalControlServer(str(IPC_SOCKET), self._handle_ipc, allowed_uid=0)
        self._worker: threading.Thread | None = None
        self._worker_lock = threading.RLock()
        self._arm_requested = False
        self._last_error: str | None = None
        self._stop_event = threading.Event()
        self._lock_fd: int | None = None

    def _firewall_changed(self, interface: str) -> None:
        if not self.firewall.is_open(interface):
            self._write_firewall_state(None)
            return
        state = self.firewall.export_state(interface)
        opened_by_service = (
            self._pxe_state is None or self._pxe_state["interface"] != interface
        )
        added_ports = [] if opened_by_service else sorted(
            set(state["ports"]) - self._base_firewall_ports
        )
        added_protocols = [] if opened_by_service else sorted(
            set(state.get("protocols", [])) - self._base_firewall_protocols
        )
        self._write_firewall_state({
            "interface": interface,
            "firewall": state,
            "opened_by_service": opened_by_service,
            "added_ports": added_ports,
            "added_protocols": added_protocols,
        })

    def _write_firewall_state(self, value: dict[str, Any] | None) -> None:
        if value is None:
            try:
                info = os.lstat(FIREWALL_STATE)
                if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != 0:
                    raise DeploymentServiceError("deployment firewall state path is unsafe")
                FIREWALL_STATE.unlink()
            except FileNotFoundError:
                pass
            return
        record = {"schema_version": 1, "added_protocols": [], **value}
        fd, temporary = tempfile.mkstemp(prefix=".deployment-firewall.", dir=RUNTIME_DIRECTORY)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(record, stream, sort_keys=True, separators=(",", ":"))
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, FIREWALL_STATE)
            directory_fd = os.open(RUNTIME_DIRECTORY, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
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

    def _acquire_instance_lock(self) -> None:
        info = os.lstat(RUNTIME_DIRECTORY)
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or info.st_uid != 0 or info.st_mode & 0o022):
            raise DeploymentServiceError("service runtime directory must be root-owned and not group/other-writable")
        fd = os.open(
            LOCK_FILE,
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
            0o600,
        )
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_nlink != 1 or info.st_mode & 0o077):
            os.close(fd)
            raise DeploymentServiceError("deployment service lock file is unsafe")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            raise DeploymentServiceError("another Feclora deployment service instance is already active") from exc
        self._lock_fd = fd

    def _status(self) -> dict[str, Any]:
        clients = self.coordinator.clients()
        # Progress is a snapshot shared by all clients; collect it once so a
        # large deployment reports one coherent view without repeated work.
        progress_by_client = self.control.client_progress()
        result: dict[str, Any] = {
            "job_id": self.job.job_id,
            "job_state": self.coordinator.state.value,
            "operation": self.job.operation,
            "image_id": self.job.image_id,
            "transport": self.job.transport,
            "network_interface": self.server_interface,
            "clients": [
                {
                    "mac_address": item.mac_address, "state": item.state.value,
                    "progress": progress_by_client.get(item.mac_address),
                }
                for item in clients[:128]
            ],
            "client_count": len(clients),
            "clients_truncated": len(clients) > 128,
            "listener_address": self.control.bound_address,
            "listener_errors": self.control.listener_errors[-5:],
            "worker_active": bool(self._worker and self._worker.is_alive()),
            "last_error": self._last_error,
            "automatic_resume": False,
            "admission_closed": getattr(self.coordinator, "admission_closed", True),
            "admission_mode": getattr(self.job, "admission_mode", None),
            "max_clients": getattr(self.job, "max_clients", None),
            "max_duration_seconds": getattr(self.job, "max_duration_seconds", None),
        }
        return result

    def _handle_ipc(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == "status":
            return self._status()
        base_params = {"job_id", "confirmation"}
        allowed_params = (
            (base_params, base_params | {"passphrase"})
            if action == "arm" else (base_params,)
        )
        if set(params) not in allowed_params:
            raise DeploymentServiceError("deployment command has missing or unknown parameters")
        if params["job_id"] != self.job.job_id:
            raise DeploymentServiceError("command job UUID does not match the active job")
        confirmation = params["confirmation"]
        if not isinstance(confirmation, str) or len(confirmation) > 512:
            raise DeploymentServiceError("operator confirmation is invalid")
        if action == "arm":
            if self.job.operation in {"save", "clone"}:
                if not self.job.source_device:
                    raise DeploymentServiceError("source device is unavailable")
                required = f"ARM {self.job.job_id} AND READ {self.job.source_device}"
            else:
                required = f"ARM {self.job.job_id}"
            if confirmation != required:
                raise DeploymentServiceError("arm confirmation does not match the exact job-specific phrase")
            with self._worker_lock:
                if self._stop_event.is_set():
                    raise DeploymentServiceError("service shutdown has begun; refusing to arm a new storage operation")
                if self._arm_requested or self.coordinator.state is not JobState.CREATED:
                    raise DeploymentServiceError("job is already armed, running or terminal")
                clients = self.coordinator.clients()
                ready_count = sum(client.state is ClientState.READY for client in clients)
                if not self.coordinator.can_start():
                    raise DeploymentServiceError(
                        f"start condition is not met: {ready_count} READY Client(s); "
                        f"{self.job.minimum_ready_clients} required"
                    )
                if self.job.start_policy == "manual" and getattr(self.job, "boot_method", "iso") != "pxe" and (
                    len(clients) != len(self.job.authorized_clients)
                    or ready_count != len(self.job.authorized_clients)
                ):
                    raise DeploymentServiceError(
                        "manual start requires every selected Client to be connected and READY"
                    )
                passphrase_required = self.control.operation_passphrase_required()
                passphrase_supplied = "passphrase" in params
                if passphrase_required and not passphrase_supplied:
                    raise DeploymentServiceError(
                        "this encrypted image job requires the one-time symmetric age passphrase"
                    )
                if not passphrase_required and passphrase_supplied:
                    raise DeploymentServiceError(
                        "a passphrase must not be supplied for an unencrypted image job"
                    )
                if passphrase_required:
                    passphrase = params["passphrase"]
                    if (not isinstance(passphrase, str) or not passphrase
                            or len(passphrase.encode("utf-8")) > 1024
                            or any(char in passphrase for char in "\r\n\x00")):
                        raise DeploymentServiceError("image jobs require a 1-1024 byte age passphrase")
                    try:
                        self.control.set_operation_passphrase(passphrase)
                    except Exception as exc:
                        raise DeploymentServiceError(f"cannot set deployment age passphrase: {exc}") from exc
                self._arm_requested = True
                self._worker = threading.Thread(
                    target=self._run_job, name="feclora-deployment-job", daemon=True,
                )
                try:
                    self._worker.start()
                except Exception as exc:
                    self._worker = None
                    self._arm_requested = False
                    clear_passphrase = getattr(self.control, "clear_operation_passphrase", None)
                    if callable(clear_passphrase):
                        clear_passphrase()
                    raise DeploymentServiceError(
                        f"cannot start deployment worker: {exc}"
                    ) from exc
            return {"job_id": self.job.job_id, "accepted": True,
                    "message": "Explicit arm accepted; the existing deployment engine is executing in the service."}
        if action == "cancel":
            if confirmation != "CANCEL " + self.job.job_id:
                raise DeploymentServiceError("cancel confirmation must match the exact job UUID")
            with self._worker_lock:
                if self._arm_requested or self.coordinator.state is not JobState.CREATED:
                    raise DeploymentServiceError(
                        "safe cancellation is available only before arming; active disk I/O is never interrupted"
                    )
                self.control.cancel()
            return {"job_id": self.job.job_id, "job_state": self.coordinator.state.value,
                    "accepted": True,
                    "message": "Unarmed job cancelled; no storage operation was started."}
        raise DeploymentServiceError("unsupported deployment service action")

    def _update_pxe_admission(self) -> None:
        """Mirror the live HTTP admission window into the deployment coordinator."""
        if getattr(self, "_pxe_admission", None) is None:
            return
        try:
            with urllib.request.urlopen("http://127.0.0.1:8765/pxe/status", timeout=3) as response:
                status = json.loads(response.read(8192).decode("utf-8"))
        except (OSError, urllib.error.URLError, TimeoutError, UnicodeError, json.JSONDecodeError) as exc:
            raise DeploymentServiceError(f"cannot read active PXE admission status: {exc}") from exc
        if (not isinstance(status, dict)
                or status.get("max_clients") != self.job.max_clients
                or status.get("max_duration_seconds") != self.job.max_duration_seconds
                or status.get("active") is not True
                or status.get("job_id") != self.job.job_id
                or status.get("admission_mode") != self.job.admission_mode
                or isinstance(status.get("clients_served"), bool)
                or not isinstance(status.get("clients_served"), int)
                or not 0 <= status["clients_served"] <= 4096
                or not isinstance(status.get("accepting"), bool)):
            raise DeploymentServiceError(
                "active PXE admission limits do not match the DeploymentJob; stop PXE and restart it with the job's limits"
            )
        self.coordinator.set_admitted_client_count(status["clients_served"])
        if not status["accepting"]:
            self.coordinator.close_admission()

    def _maybe_auto_arm(self) -> bool:
        """Arm unattended jobs once every selected Client has reached READY."""
        if self.job.start_policy != "automatic":
            return False
        if (self.control.operation_passphrase_required()
                and getattr(self.control, "_operation_passphrase", None) is None):
            # The operator must enter the phrase at the coordinator before
            # any unattended image job can be armed. Never spin up workers
            # that are guaranteed to fail the mandatory phrase gate.
            return False
        with self._worker_lock:
            if (self._stop_event.is_set()
                    or self._arm_requested
                    or self.coordinator.state is not JobState.CREATED
                    or not self.coordinator.can_start()):
                return False
            self._arm_requested = True
            self._worker = threading.Thread(
                target=self._run_job,
                name="feclora-deployment-auto-job",
                daemon=True,
            )
            try:
                self._worker.start()
            except Exception as exc:
                self._worker = None
                self._arm_requested = False
                self._last_error = f"cannot start automatic deployment worker: {exc}"[:512]
                return False
            return True

    def _run_job(self) -> None:
        self._last_error = None
        try:
            if self.job.operation == "clone":
                self.control.run_remote_clone_job(
                    operation_log_path="/var/lib/feclora/operations.jsonl",
                )
            elif self.job.operation == "restore" and self.job.transport in {"multicast", "auto"}:
                udpcast = udpcast_config_for_job(
                    self.job, min_receivers=self.job.minimum_ready_clients,
                    network_interface=self.server_interface,
                )
                if self.job.transport == "auto":
                    self.control.run_auto_restore_job(
                        self.repository_path, self.manifest_path,
                        udpcast_config=udpcast,
                    )
                else:
                    self.control.run_multicast_restore_job(
                        self.repository_path, self.manifest_path,
                        udpcast_config=udpcast,
                    )
            elif self.job.operation == "restore":
                self.control.run_unicast_restore_job(
                    self.repository_path, self.manifest_path,
                )
            else:
                self.control.run_one_client_job(
                    self.repository_path,
                    manifest_path=self.manifest_path,
                )
        except Exception as exc:
            self._last_error = str(exc)[:512]
            # Do not retry or reconstruct a live session. The journal remains
            # authoritative; interrupted states require operator inspection.
        finally:
            clear_passphrase = getattr(self.control, "clear_operation_passphrase", None)
            if callable(clear_passphrase):
                clear_passphrase()
            with self._worker_lock:
                if self.coordinator.state is JobState.CREATED:
                    self._arm_requested = False

    def run(self) -> None:
        self._acquire_instance_lock()
        service_start_recorded = False
        repository_lock_fd = None
        s3_usage_lock_fd = None
        s3_temporary = None
        try:
            if getattr(self.job, "image_url", None) is not None:
                try:
                    from feclora.storage.http_image_set import download_http_image_set
                    self._http_temporary = tempfile.TemporaryDirectory(prefix="feclora-deployment-http-")
                    os.chmod(self._http_temporary.name, 0o700)
                    download_http_image_set(self.job.image_url, self.job.image_id, self._http_temporary.name)
                    self.repository_path = self._http_temporary.name
                    self.manifest_path = str(Path(self.repository_path) / (self.job.image_id + ".manifest.json"))
                except Exception as exc:
                    raise DeploymentServiceError(f"coordinator HTTP restore source verification failed: {exc}") from exc
            elif getattr(self, "_s3_repository_id", None) is not None:
                try:
                    s3_usage_lock_fd = self._s3_manager.acquire_usage_lock(self._s3_repository_id)
                    self._s3_object_repository = self._s3_manager.repository(self._s3_repository_id)
                    s3_temporary = tempfile.TemporaryDirectory(prefix="feclora-deployment-s3-")
                    self.repository_path = s3_temporary.name
                    os.chmod(self.repository_path, 0o700)
                    if self.job.operation == "restore":
                        self._s3_object_repository.download_image_set(self.job.image_id, self.repository_path)
                        self.manifest_path = str(Path(self.repository_path) / (self.job.image_id + ".manifest.json"))
                except Exception as exc:
                    raise DeploymentServiceError(
                        f"selected S3 repository cannot be leased and staged for this deployment: {exc}"
                    ) from exc
            elif self.job.operation == "restore" and self.job.repository_id is not None:
                from feclora.storage.repository_manager import RemoteRepositoryManager
                manager = RemoteRepositoryManager()
                try:
                    repository_lock_fd = manager.acquire_usage_lock(self.job.repository_id)
                    self.repository_path = manager.resolve(self.job.repository_id, write=False)
                    self.manifest_path = str(Path(self.repository_path) / (self.job.image_id + ".manifest.json"))
                except Exception as exc:
                    raise DeploymentServiceError(
                        f"selected image repository cannot be leased and verified for this restore: {exc}"
                    ) from exc
            if self.job.operation == "restore":
                from feclora.storage.image_manifest import ImageManifest
                manifest_path = Path(self.manifest_path)
                try:
                    manifest_info = os.lstat(manifest_path)
                    if (not stat.S_ISREG(manifest_info.st_mode)
                            or stat.S_ISLNK(manifest_info.st_mode)
                            or manifest_info.st_size > 1024 * 1024):
                        raise DeploymentServiceError("restore image manifest is not a safe bounded regular file")
                    manifest = ImageManifest.from_json(manifest_path.read_text(encoding="utf-8"))
                    if manifest.image_id != self.job.image_id:
                        raise DeploymentServiceError("restore manifest belongs to a different image")
                except DeploymentServiceError:
                    raise
                except Exception as exc:
                    raise DeploymentServiceError(f"restore image manifest cannot be inspected: {exc}") from exc
                self.control.require_operation_passphrase = any(
                    artifact.encryption == "age" for artifact in manifest.artifacts
                )
            recover_stale_runtime_artifacts(lock_held=True)
            if (self._pxe_state is not None
                    and self._pxe_state["interface"] == self.server_interface):
                self.firewall.adopt(self.server_interface, self._pxe_state["firewall"])
            self.journal({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "job_id": self.job.job_id,
                "event": "service_started",
                "job_state": self.coordinator.state.value,
                "detail": "Persistent Server control service started; no storage operation armed.",
            })
            service_start_recorded = True
            self.firewall.on_change = self._firewall_changed
            if getattr(self, "_pxe_admission", None) is not None:
                self._pxe_admission.start_job(
                    self.job.job_id, self.job.admission_mode,
                    coordinator_address=self.job.coordinator_address,
                    coordinator_port=self.job.coordinator_port,
                )
            self.control.start(
                self.config.bind_address, self.config.port,
                firewall_state_callback=self._write_firewall_state,
            )
            self.ipc.start()
            if getattr(self, "_pxe_admission", None) is not None:
                self._update_pxe_admission()
            while not self._stop_event.wait(0.5):
                self._update_pxe_admission()
                self._maybe_auto_arm()
        finally:
            try:
                self.ipc.stop()
                # A service stop must never tear down an control session
                # while the worker may be writing a target disk. Let the active
                # engine reach its own terminal state before closing TCP sessions.
                if self._worker is not None and self._worker.is_alive():
                    self._worker.join()
            finally:
                try:
                    self.control.stop()
                    if getattr(self, "_pxe_admission", None) is not None:
                        self._pxe_admission.stop_job(self.job.job_id)
                    if (service_start_recorded and self.coordinator.state is JobState.CREATED
                            and not self.coordinator.clients()):
                        self.journal({
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "job_id": self.job.job_id,
                            "event": "service_stopped",
                            "job_state": JobState.CREATED.value,
                            "detail": "Service stopped cleanly before any Client session or storage operation.",
                        })
                finally:
                    if repository_lock_fd is not None:
                        os.close(repository_lock_fd)
                        repository_lock_fd = None
                    if s3_usage_lock_fd is not None:
                        os.close(s3_usage_lock_fd)
                        s3_usage_lock_fd = None
                    if s3_temporary is not None:
                        s3_temporary.cleanup()
                        s3_temporary = None
                    if getattr(self, "_http_temporary", None) is not None:
                        self._http_temporary.cleanup()
                        self._http_temporary = None
                    if self._lock_fd is not None:
                        os.close(self._lock_fd)
                        self._lock_fd = None

    def stop(self) -> None:
        self._stop_event.set()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Feclora persistent deployment Server service")
    parser.add_argument("--job-id")
    parser.add_argument("--recover-runtime", action="store_true")
    args = parser.parse_args(argv)
    if args.recover_runtime:
        try:
            recover_stale_runtime_artifacts()
            return 0
        except Exception as exc:
            print(f"feclora deployment runtime recovery: {exc}", file=sys.stderr)
            return 1
    if not args.job_id:
        parser.error("--job-id is required unless --recover-firewall is selected")
    service = None
    try:
        service = DeploymentService(args.job_id)
        signal.signal(signal.SIGTERM, lambda _signum, _frame: service.stop())
        signal.signal(signal.SIGINT, lambda _signum, _frame: service.stop())
        service.run()
        return 0
    except Exception as exc:
        print(f"feclora deployment service: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
