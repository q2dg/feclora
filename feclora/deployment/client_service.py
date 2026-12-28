"""Persistent Client deployment-job runtime."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import signal
import subprocess
import stat
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from feclora.deployment.client_runtime import execute_client_image_job
from feclora.deployment.multicast_runtime import execute_multicast_restore
from feclora.deployment.control import (
    DeploymentControlError, LocalTargetApproval, join_deployment, send_control_message,
)
from feclora.deployment.runtime_config import ClientRuntimeConfig, load_client_runtime_config
from feclora.network.firewall import PXEFirewall
from feclora.storage.inventory import collect_inventory
from feclora.storage.source_safety import SourceSafetyError, check_capture_source_safe


CLIENT_JOB_DIRECTORY = Path("/var/lib/feclora/client-jobs")
RUNTIME_DIRECTORY = Path("/run/feclora")
JOB_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
TERMINAL_PHASES = {"completed", "failed", "cancelled", "interrupted"}


def execute_client_post_action(action: str, *, runner=subprocess.run) -> str | None:
    """Run only the fixed reboot/poweroff actions after a verified successful job."""
    commands = {
        "reboot": ["systemctl", "reboot"],
        "poweroff": ["systemctl", "poweroff"],
    }
    if action == "none":
        return None
    argv = commands.get(action)
    if argv is None:
        return "unsupported post-operation action"
    try:
        result = runner(
            argv, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, check=False, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"could not request {action}: {exc}"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        return f"systemctl {action} failed" + (f": {detail[:256]}" if detail else "")
    return None


def _select_multicast_interface(group: str) -> str:
    """Let the kernel routing table select the Client's multicast egress interface."""
    try:
        result = subprocess.run(
            ["ip", "-o", "route", "get", group],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            check=False, timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClientJobServiceError(f"cannot resolve multicast route: {exc}") from exc
    if result.returncode != 0:
        raise ClientJobServiceError("no route is available for the multicast group")
    tokens = result.stdout.split()
    try:
        interface = tokens[tokens.index("dev") + 1]
    except (ValueError, IndexError) as exc:
        raise ClientJobServiceError("multicast route does not identify a local interface") from exc
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,15}", interface):
        raise ClientJobServiceError("multicast route returned an invalid interface name")
    from feclora.network.interface_discovery import (
        InterfaceDiscoveryError, discover_interface_addresses, discover_interface_links,
    )
    try:
        links = discover_interface_links()
        selected = next((item for item in links if item.interface == interface), None)
        if selected is None or not selected.up:
            raise ClientJobServiceError("multicast route selected an interface that is not UP")
        if not selected.multicast:
            raise ClientJobServiceError("multicast route selected an interface without multicast support")
        discover_interface_addresses(interface)
    except InterfaceDiscoveryError as exc:
        raise ClientJobServiceError(f"multicast receive interface is not ready: {exc}") from exc
    return interface


class ClientJobServiceError(RuntimeError):
    """Raised when a local Client job request or lifecycle is unsafe."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate Client job field")
        result[key] = value
    return result

def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON numeric constant: {value}")


def _job_paths(job_id: str) -> tuple[Path, Path, Path]:
    if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
        raise ClientJobServiceError("job_id must be a canonical UUID")
    return (
        CLIENT_JOB_DIRECTORY / f"{job_id}.request.json",
        CLIENT_JOB_DIRECTORY / f"{job_id}.status.json",
        RUNTIME_DIRECTORY / "deployment.lock",
    )


def _ensure_directory() -> None:
    try:
        CLIENT_JOB_DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = os.lstat(CLIENT_JOB_DIRECTORY)
    except OSError as exc:
        raise ClientJobServiceError(f"cannot prepare private Client job directory: {exc}") from exc
    if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_uid != 0 or info.st_mode & 0o077):
        raise ClientJobServiceError("Client job directory must be a private root-owned real directory")


def _ensure_runtime_directory() -> None:
    try:
        RUNTIME_DIRECTORY.mkdir(mode=0o755, parents=True, exist_ok=True)
        info = os.lstat(RUNTIME_DIRECTORY)
    except OSError as exc:
        raise ClientJobServiceError(f"cannot prepare deployment runtime directory: {exc}") from exc
    if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_uid != 0 or info.st_mode & 0o077):
        raise ClientJobServiceError("deployment runtime directory is unsafe")


def _read_private_json(path: Path, *, limit: int = 8192) -> dict[str, Any]:
    try:
        info = os.lstat(path)
        if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or info.st_uid != 0 or info.st_mode & 0o077 or info.st_size > limit):
            raise ClientJobServiceError(f"private Client job file is unsafe: {path.name}")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            opened = os.fstat(fd)
            if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != 0
                    or opened.st_mode & 0o077 or opened.st_nlink != 1
                    or opened.st_size > limit
                    or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)):
                raise ClientJobServiceError(f"private Client job file changed during inspection: {path.name}")
            chunks = []
            remaining = opened.st_size
            while remaining:
                part = os.read(fd, min(65536, remaining))
                if not part:
                    raise ClientJobServiceError(f"private Client job file was truncated: {path.name}")
                chunks.append(part)
                remaining -= len(part)
            if os.read(fd, 1):
                raise ClientJobServiceError(f"private Client job file grew during inspection: {path.name}")
            raw = b"".join(chunks)
        finally:
            os.close(fd)
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_json_constant)
    except ClientJobServiceError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ClientJobServiceError(f"cannot read private Client job file {path.name}: {exc}") from exc
    if not isinstance(value, dict):
        raise ClientJobServiceError("private Client job document must be a JSON object")
    return value


def _write_private_json(path: Path, value: dict[str, Any]) -> None:
    _ensure_directory()
    if os.path.lexists(path):
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != 0:
            raise ClientJobServiceError(f"refusing to overwrite unsafe Client job file: {path.name}")
    fd, temporary = tempfile.mkstemp(prefix=".client-job-", dir=CLIENT_JOB_DIRECTORY)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(CLIENT_JOB_DIRECTORY, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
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


def _remove_pending_request(path: Path, job_id: str) -> None:
    """Remove only this job's validated private request, if it survived process exit."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ClientJobServiceError("cannot inspect pending Client request during cleanup") from exc
    if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_uid != 0 or info.st_mode & 0o077
            or info.st_nlink != 1 or info.st_size > 8192):
        raise ClientJobServiceError("pending Client job request is unsafe during interruption cleanup")
    request = _read_private_json(path, limit=8192)
    if request.get("job_id") != job_id:
        raise ClientJobServiceError("pending Client request belongs to a different job")
    try:
        current = os.lstat(path)
    except FileNotFoundError:
        return
    if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
        raise ClientJobServiceError("pending Client request changed during interruption cleanup")
    path.unlink()


def _cleanup_interactive_pxe_marker(job_id: str) -> None:
    marker = Path("/run/feclora/pxe/interactive-job.json")
    if os.path.lexists(marker):
        _remove_pending_request(marker, job_id)


def mark_client_job_interrupted(job_id: str) -> None:
    """Mark a nonterminal Client record after its systemd process has exited."""
    _ensure_directory()
    request_path, status_path, _lock_path = _job_paths(job_id)
    if not os.path.lexists(status_path):
        # systemd can fail before ExecStart creates the first status document
        # (for example, an ExecStartPre or interpreter failure). Do not leave
        # the durable request looking queued or let O_EXCL block a later retry.
        try:
            request_info = os.lstat(request_path)
        except FileNotFoundError:
            _cleanup_interactive_pxe_marker(job_id)
            return
        if (not stat.S_ISREG(request_info.st_mode) or stat.S_ISLNK(request_info.st_mode)
                or request_info.st_uid != 0 or request_info.st_mode & 0o077
                or request_info.st_size > 8192):
            raise ClientJobServiceError("pending Client job request is unsafe during interruption recovery")
        status = {
            "schema_version": 1, "job_id": job_id, "phase": "interrupted",
            "target_description": None, "progress": None, "network_interface": None,
            "success": False,
            "detail": "Client service exited before its initial status was written. No automatic reconnect or storage resume was attempted.",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        _write_private_json(status_path, status)
        _remove_pending_request(request_path, job_id)
        _cleanup_interactive_pxe_marker(job_id)
        return
    status = _read_private_json(status_path, limit=16384)
    schema_version = status.get("schema_version")
    if (isinstance(schema_version, bool) or not isinstance(schema_version, int)
            or schema_version != 1 or status.get("job_id") != job_id
            or not isinstance(status.get("phase"), str)):
        raise ClientJobServiceError(
            "Client job status identity or schema does not match the interrupted job"
        )
    if status.get("phase") not in TERMINAL_PHASES:
        status.update({
            "phase": "interrupted",
            "success": False,
            "detail": "Client service exited before a terminal result. No automatic reconnect or storage resume was attempted.",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        _write_private_json(status_path, status)
    # A crash can occur after the first status is atomically written but
    # before run() unlinks the durable request. Reconcile that window too,
    # including when the status was already terminal.
    _remove_pending_request(request_path, job_id)
    _cleanup_interactive_pxe_marker(job_id)



class ClientDeploymentService:
    def __init__(self, job_id: str):
        self.job_id = job_id
        self.request_path, self.status_path, self.lock_path = _job_paths(job_id)
        self._lock_fd: int | None = None
        self._status_lock = threading.RLock()
        self._phase = "created"
        self._status: dict[str, Any] = {
            "schema_version": 1, "job_id": job_id, "phase": "created",
            "target_description": None, "progress": None,
            "network_interface": None,
            "success": None, "detail": "", "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def _acquire_lock(self) -> None:
        _ensure_directory()
        _ensure_runtime_directory()
        self._lock_fd = os.open(
            self.lock_path,
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
            0o600,
        )
        try:
            info = os.fstat(self._lock_fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                    or info.st_mode & 0o077 or info.st_nlink != 1):
                raise ClientJobServiceError("Client job lock file is unsafe")
            fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(self._lock_fd)
            self._lock_fd = None
            raise ClientJobServiceError("another Client service already owns this job") from exc
        except Exception:
            os.close(self._lock_fd)
            self._lock_fd = None
            raise

    def _set_status(self, phase: str, *, detail: str | None = None,
                    success: bool | None = None, target_description: str | None = None,
                    progress: dict[str, int | None] | None = None,
                    network_interface: str | None = None,
                    target_type: str | None = None) -> None:
        with self._status_lock:
            self._phase = phase
            self._status.update({
                "phase": phase,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })
            if detail is not None:
                self._status["detail"] = detail[:1024]
            if success is not None:
                self._status["success"] = success
            if target_description is not None:
                self._status["target_description"] = target_description[:256]
            if progress is not None:
                self._status["progress"] = progress
            if network_interface is not None:
                self._status["network_interface"] = network_interface
            if target_type is not None:
                self._status["target_type"] = target_type
            _write_private_json(self.status_path, self._status)

    @staticmethod
    def _find_device(device_path: str, target_type: str) -> dict[str, Any]:
        inventory = collect_inventory()
        if target_type == "logical_volume":
            topology = inventory.get("volume_topology", {})
            if topology.get("status") != "available":
                raise ClientJobServiceError("LVM topology is unavailable for local target validation")
            devices: list[dict[str, Any]] = []

            def visit(items: list[dict[str, Any]]) -> None:
                for item in items:
                    if isinstance(item, dict):
                        devices.append(item)
                        children = item.get("children")
                        if isinstance(children, list):
                            visit(children)

            visit(inventory.get("devices", []))
            all_lvs = [
                lv for group in topology.get("volume_groups", [])
                for lv in group.get("logical_volumes", [])
                if isinstance(lv, dict) and lv.get("major_minor")
            ]
            identity_counts: dict[str, int] = {}
            for lv in all_lvs:
                identity_counts[lv["major_minor"]] = identity_counts.get(lv["major_minor"], 0) + 1
            matches: list[dict[str, Any]] = []
            for group in topology.get("volume_groups", []):
                if group.get("status") != "healthy":
                    continue
                for lv in group.get("logical_volumes", []):
                    if (not isinstance(lv, dict) or lv.get("path") != device_path
                            or lv.get("segment_type") not in {"linear", "thin"}
                            or lv.get("snapshot") or lv.get("hidden")
                            or lv.get("health") not in (None, "", "-", "ok", "healthy")
                            or not lv.get("major_minor")
                            or identity_counts.get(lv["major_minor"]) != 1):
                        continue
                    backing = [item for item in devices if item.get("major_minor") == lv["major_minor"]]
                    if len(backing) == 1 and backing[0].get("type") == "lvm":
                        matches.append({**backing[0], **lv, "path": lv["path"], "type": "lvm"})
            if len(matches) != 1:
                raise ClientJobServiceError("selected logical volume is not uniquely present in healthy local LVM inventory")
            return matches[0]

        expected_type = "disk" if target_type == "disk" else "part"
        matches: list[dict[str, Any]] = []

        def visit_devices(items: list[dict[str, Any]]) -> None:
            for item in items:
                if item.get("path") == device_path and item.get("type") == expected_type:
                    matches.append(item)
                children = item.get("children")
                if isinstance(children, list):
                    visit_devices(children)

        visit_devices(inventory.get("devices", []))
        if len(matches) != 1:
            raise ClientJobServiceError("selected local target is not uniquely present in the current block-device inventory")
        return matches[0]

    @staticmethod
    def _find_unattended_disk(job: Any, mac_address: str) -> dict[str, Any]:
        """Resolve one disk or pre-existing partition using stable parent identity."""
        if job.operation != "restore" or job.transport not in {"unicast", "multicast"} or job.target_type not in {"disk", "partition"}:
            raise ClientJobServiceError("unattended deployment supports unicast or multicast disk/partition restore only")
        if job.boot_method == "pxe":
            if job.target_type != "disk" or job.source_size_bytes is None or job.logical_sector_size not in {512, 4096}:
                raise ClientJobServiceError("unattended PXE job lacks verified whole-disk image geometry")
            from feclora.storage.inventory import InventoryError, select_unique_internal_disk
            try:
                inventory = collect_inventory()
                source = {
                    "type": "disk", "path": "/dev/feclora-image-source",
                    "size_bytes": job.source_size_bytes,
                    "logical_sector_size": job.logical_sector_size,
                    "mountpoints": [],
                }
                selected = select_unique_internal_disk(inventory.get("devices", []), source)
            except InventoryError as exc:
                raise ClientJobServiceError(f"automatic PXE target selection failed: {exc}") from exc
            path = selected.get("path")
            if not isinstance(path, str) or not path.startswith("/dev/") or os.path.normpath(path) != path:
                raise ClientJobServiceError("resolved automatic PXE target has an invalid device path")
            return selected
        selector = next(((wwn, serial, partuuid) for mac, wwn, serial, partuuid in job.target_bindings if mac == mac_address.lower()), None)
        if selector is None:
            raise ClientJobServiceError("unattended non-PXE job must bind this Client to a stable target identity")
        wwn, serial, partuuid = selector
        inventory = collect_inventory()
        parents: list[dict[str, Any]] = []
        def visit(items: list[dict[str, Any]]) -> None:
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "disk":
                    actual_wwn, actual_serial = item.get("wwn"), item.get("serial")
                    if ((wwn is None or (isinstance(actual_wwn, str) and actual_wwn.strip().lower() == wwn.lower()))
                        and (serial is None or (isinstance(actual_serial, str) and actual_serial.strip() == serial))):
                        parents.append(item)
                children = item.get("children")
                if isinstance(children, list):
                    visit(children)
        visit(inventory.get("devices", []))
        if len(parents) != 1:
            raise ClientJobServiceError("unattended parent-disk identity must resolve exactly one local whole disk")
        parent = parents[0]
        if job.target_type == "disk":
            selected = parent
        else:
            children = parent.get("children")
            matches = [item for item in children if isinstance(item, dict) and item.get("type") == "part"
                       and isinstance(item.get("partuuid"), str)
                       and item["partuuid"].strip().lower() == str(partuuid).lower()] if isinstance(children, list) else []
            if len(matches) != 1:
                raise ClientJobServiceError("PARTUUID must resolve exactly one existing partition on the bound parent disk")
            selected = {**matches[0], "wwn": parent.get("wwn"), "serial": parent.get("serial"),
                        "parent_path": parent.get("path"), "parent_major_minor": parent.get("major_minor")}
        path = selected.get("path")
        if not isinstance(path, str) or not path.startswith("/dev/") or os.path.normpath(path) != path:
            raise ClientJobServiceError("resolved unattended target has an invalid device path")
        return selected

    def _handle_signal(self, _signum: int, _frame: Any) -> None:
        if self._phase == "running":
            # Do not interrupt a block-device operation during orderly shutdown.
            return
        raise SystemExit(0)

    def run(self) -> None:
        self._acquire_lock()
        try:
            from feclora.deployment.service import recover_stale_runtime_artifacts
            recover_stale_runtime_artifacts(lock_held=True)
            request = _read_private_json(self.request_path)
            expected = {"schema_version", "job_id", "host", "device_path", "confirmation", "compression", "network_interface"}
            optional = {"source_address", "image_encrypt", "image_sign", "unattended", "port", "pxe_interactive", "client_mac"}
            schema_version = request.get("schema_version")
            if (not expected.issubset(request) or set(request) - expected - optional
                    or isinstance(schema_version, bool) or schema_version != 1
                    or request.get("job_id") != self.job_id):
                raise ClientJobServiceError("Client job request has an invalid schema or job identifier")
            unattended = request.get("unattended", False)
            pxe_interactive = request.get("pxe_interactive", False)
            if (not isinstance(unattended, bool) or not isinstance(pxe_interactive, bool)
                    or (unattended and pxe_interactive)):
                raise ClientJobServiceError("Client request mode flags are invalid")
            host = request["host"]
            device_path = request["device_path"]
            confirmation = request["confirmation"]
            compression = request["compression"]
            network_interface = request["network_interface"]
            source_address = request.get("source_address")
            image_encrypt = request.get("image_encrypt", False)
            image_sign = request.get("image_sign", False)
            control_port = request.get("port")
            client_mac = request.get("client_mac")
            if not isinstance(image_encrypt, bool) or not isinstance(image_sign, bool):
                raise ClientJobServiceError("per-image encryption/signing choices must be boolean")
            if (not isinstance(host, str) or not host or len(host) > 253
                    or any(ord(char) < 33 for char in host)):
                raise ClientJobServiceError("Server host is invalid")
            if unattended:
                if (device_path is not None or confirmation is not None
                        or network_interface is not None or source_address is not None
                        or image_encrypt or image_sign or compression != "none"):
                    raise ClientJobServiceError("unattended shared-answer request contains interactive or save-only options")
                if control_port is not None and (
                    isinstance(control_port, bool) or not isinstance(control_port, int)
                    or not 1024 <= control_port <= 65535
                ):
                    raise ClientJobServiceError("unattended Client control port is invalid")
            elif pxe_interactive:
                if (not isinstance(device_path, str) or not device_path.startswith("/dev/")
                        or len(device_path) > 256 or os.path.normpath(device_path) != device_path
                        or not isinstance(confirmation, str) or len(confirmation) > 512
                        or not isinstance(network_interface, str) or not isinstance(source_address, str)
                        or image_encrypt or image_sign or compression != "none"):
                    raise ClientJobServiceError("interactive PXE request requires an approved local target and control network")
                if isinstance(control_port, bool) or not isinstance(control_port, int) or not 1024 <= control_port <= 65535:
                    raise ClientJobServiceError("interactive PXE Client control port is invalid")
                if (not isinstance(client_mac, str)
                        or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", client_mac)):
                    raise ClientJobServiceError("interactive PXE request has an invalid client MAC")
            else:
                if (not isinstance(device_path, str) or not device_path.startswith("/dev/")
                        or len(device_path) > 256 or os.path.normpath(device_path) != device_path):
                    raise ClientJobServiceError("selected local device path is invalid")
                if not isinstance(confirmation, str) or len(confirmation) > 512:
                    raise ClientJobServiceError("local target confirmation is invalid")
                control_port = None
            if not isinstance(compression, str) or compression not in {"none", "gzip", "xz"}:
                raise ClientJobServiceError("capture compression must be none, gzip or xz")
            if source_address is not None and network_interface is None:
                raise ClientJobServiceError("Client source address requires its selected interface")
            if network_interface is not None:
                if (not isinstance(network_interface, str)
                        or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,15}", network_interface)
                        or (source_address is not None and not isinstance(source_address, str))):
                    raise ClientJobServiceError("selected Client interface/source address is invalid")
                from feclora.network.interface_discovery import discover_interface_addresses
                try:
                    current_addresses = discover_interface_addresses(network_interface)
                except Exception as exc:
                    raise ClientJobServiceError(f"selected Client interface is unavailable: {exc}") from exc
                available_addresses = {item.address for item in current_addresses}
                if source_address is None:
                    if len(available_addresses) != 1:
                        raise ClientJobServiceError(
                            "selected Client interface must have exactly one address unless a source address is specified"
                        )
                    source_address = next(iter(available_addresses))
                elif source_address not in available_addresses:
                    raise ClientJobServiceError("selected Client source address is no longer assigned to its interface")
            if pxe_interactive:
                cache_repository = Path("/var/lib/feclora/client-cache")
                cache_repository.mkdir(mode=0o700, parents=True, exist_ok=True)
                cache_info = os.lstat(cache_repository)
                if (not stat.S_ISDIR(cache_info.st_mode) or stat.S_ISLNK(cache_info.st_mode)
                        or cache_info.st_uid != 0 or cache_info.st_mode & 0o022):
                    raise ClientJobServiceError("interactive PXE Client cache directory is unsafe")
                config = ClientRuntimeConfig(
                    host=host, port=control_port, mac_address=client_mac.lower(),
                    repository=str(cache_repository),
                )
            else:
                config_path = os.environ.get("FECLORA_CLIENT_CONFIG", "/etc/feclora/deployment-client.json")
                config = load_client_runtime_config(config_path)
            self._set_status("connecting", detail="Connecting to the Server over the deployment network; no local disk operation has started.")
            # Keep the durable request until a first status is safely published.
            # ExecStopPost can then reconcile failures that occur during startup.
            self.request_path.unlink()

            multicast_receive_interface: str | None = None
            unattended_target_identity: tuple[str | None, str | None] | None = None
            save_repository_path: str | None = None
            save_repository_lock_fd: int | None = None
            save_repository_temporary = None
            save_image_callback = None

            def prepare_client_save_repository(job) -> None:
                nonlocal save_repository_path, save_repository_lock_fd
                nonlocal save_repository_temporary, save_image_callback
                if job.repository_id is None:
                    raise DeploymentControlError("remote save job does not name a Client-side repository")
                from feclora.storage.repository_manager import RemoteRepositoryManager
                from feclora.storage.s3_repository_manager import S3RepositoryManager
                remote_manager = RemoteRepositoryManager()
                s3_manager = S3RepositoryManager()
                remote_ids = {item["id"] for item in remote_manager.list()}
                s3_entries = {item["id"]: item for item in s3_manager.list()}
                if job.repository_id in remote_ids and job.repository_id in s3_entries:
                    raise DeploymentControlError("Client repository ID is ambiguous between filesystem and S3 storage")
                if job.repository_id in s3_entries:
                    definition = s3_entries[job.repository_id]
                    if definition.get("read_only"):
                        raise DeploymentControlError("Client S3 capture repository is read-only")
                    save_repository_lock_fd = s3_manager.acquire_usage_lock(job.repository_id)
                    s3_repository = s3_manager.repository(job.repository_id)
                    save_repository_temporary = tempfile.TemporaryDirectory(prefix="feclora-client-s3-save-")
                    os.chmod(save_repository_temporary.name, 0o700)
                    save_repository_path = save_repository_temporary.name
                    save_image_callback = lambda _manifest_path: s3_repository.upload_image_set(
                        save_repository_path, job.image_id,
                    )
                    return
                try:
                    remote_manager.resolve(job.repository_id, write=True)
                except Exception:
                    try:
                        remote_manager.mount(job.repository_id)
                    except Exception as exc:
                        raise DeploymentControlError(
                            f"Client remote capture repository cannot be mounted: {exc}"
                        ) from exc
                try:
                    save_repository_lock_fd = remote_manager.acquire_usage_lock(job.repository_id)
                    save_repository_path = remote_manager.resolve(job.repository_id, write=True)
                except Exception as exc:
                    raise DeploymentControlError(
                        f"Client remote capture repository is not writable and verified: {exc}"
                    ) from exc

            def prepare_local_target(job):
                nonlocal device_path, confirmation, multicast_receive_interface, unattended_target_identity
                if pxe_interactive and (
                    job.boot_method != "pxe" or job.admission_mode != "interactive"
                    or job.operation != "restore" or job.target_type not in {"disk", "partition"}
                ):
                    raise DeploymentControlError("interactive PXE Client can join only an interactive disk/partition restore job")
                if unattended:
                    if job.operation != "restore" or job.transport not in {"unicast", "multicast"} or job.target_type not in {"disk", "partition"}:
                        raise DeploymentControlError("unattended deployment supports unicast or multicast disk/partition restore only")
                    try:
                        resolved = self._find_unattended_disk(job, config.mac_address)
                    except ClientJobServiceError as exc:
                        raise DeploymentControlError(str(exc)) from exc
                    device_path = resolved["path"]
                    if job.boot_method == "pxe":
                        wwn, serial = resolved.get("wwn"), resolved.get("serial")
                        if not (isinstance(wwn, str) and wwn.strip()) and not (isinstance(serial, str) and serial.strip()):
                            raise DeploymentControlError("automatic PXE target lacks a stable WWN/serial identity for immediate revalidation")
                        unattended_target_identity = (wwn, serial)
                    confirmation = f"ERASE {device_path}"
                if job.operation != "save" and (image_encrypt or image_sign):
                    raise DeploymentControlError("per-image encryption/signing selections are valid only for a save job")
                if job.job_id != self.job_id or job.transport not in {"unicast", "multicast"}:
                    raise DeploymentControlError("Server job does not match this Client service request or supported transport")
                if job.operation == "save":
                    prepare_client_save_repository(job)
                if job.transport == "multicast":
                    if job.operation != "restore" or job.multicast_group is None:
                        raise DeploymentControlError("multicast transport is supported for restore jobs only")
                    try:
                        multicast_receive_interface = _select_multicast_interface(job.multicast_group)
                    except ClientJobServiceError as exc:
                        raise DeploymentControlError(str(exc)) from exc
                staging_detail = ""
                selected = self._find_device(device_path, job.target_type)
                if not job.authorizes_target(config.mac_address, selected):
                    raise DeploymentControlError(
                        "selected local target does not match this Client's job-bound WWN/serial identity"
                    )
                try:
                    info = os.stat(device_path)
                except OSError as exc:
                    raise DeploymentControlError(f"cannot inspect selected local target: {exc}") from exc
                if not stat.S_ISBLK(info.st_mode):
                    raise DeploymentControlError("selected local target is no longer a block device")
                try:
                    check_capture_source_safe(device_path)
                except SourceSafetyError as exc:
                    raise DeploymentControlError(f"selected local target is unsafe or in use: {exc}") from exc
                required = (
                    f"ERASE {device_path}"
                    if job.operation in {"restore", "clone"}
                    else f"READ {device_path}"
                )
                if confirmation != required:
                    raise DeploymentControlError("local typed target confirmation does not match the selected device and Server")
                description = " ".join(
                    str(value).replace("/dev/", "device ").replace("\n", " ")
                    for value in (
                        selected.get("model"), selected.get("size_bytes"), selected.get("serial"),
                    ) if value
                ) or ("Selected local logical volume" if job.target_type == "logical_volume" else "Selected local partition" if job.target_type == "partition" else "Selected local whole disk")
                description = " ".join(description.split())[:200]
                self._set_status(
                    "ready", detail=(
                        "Local target is present and explicitly approved. "
                        "Waiting for the Server operator to arm the job." + staging_detail
                    ),
                    target_description=description,
                )
                return LocalTargetApproval(device_path, description, confirmation)

            operation_passphrase: bytearray | None = None

            def set_age_passphrase(value: bytearray) -> None:
                nonlocal operation_passphrase
                if operation_passphrase is not None:
                    raise DeploymentControlError("Client already holds an age passphrase for this job")
                if not isinstance(value, bytearray) or not value or len(value) > 1024:
                    raise DeploymentControlError("Server supplied an invalid volatile age passphrase")
                operation_passphrase = bytearray(value)

            def execute_job(job, connection, approval):
                self._set_status("running", detail="Server armed the job. Client storage operation is in progress.")
                level = None if compression == "none" else 6

                def recheck_unattended_target() -> None:
                    # This callback is supplied only for unattended jobs. Once
                    # invoked by the restore engine, it must never silently skip
                    # the stable-identity check immediately before the first write.
                    try:
                        current = self._find_unattended_disk(job, config.mac_address)
                    except ClientJobServiceError as exc:
                        raise DeploymentControlError(f"unattended target recheck failed: {exc}") from exc
                    if (current.get("path") != approval.device_path
                            or not job.authorizes_target(config.mac_address, current)
                            or (job.boot_method == "pxe" and unattended_target_identity != (
                                current.get("wwn"), current.get("serial")
                            ))):
                        raise DeploymentControlError(
                            "unattended target identity changed after READY; refusing to write"
                        )
                    try:
                        current_info = os.stat(approval.device_path)
                    except OSError as exc:
                        raise DeploymentControlError(
                            f"cannot recheck unattended target immediately before write: {exc}"
                        ) from exc
                    if not stat.S_ISBLK(current_info.st_mode):
                        raise DeploymentControlError("unattended target is no longer a block device")
                    try:
                        check_capture_source_safe(approval.device_path)
                    except SourceSafetyError as exc:
                        raise DeploymentControlError(
                            f"unattended target became unsafe before write: {exc}"
                        ) from exc

                last_reported_bytes = 0
                last_reported_at = 0.0
                last_reported_phase = None

                def report_progress(phase: str, current: int, total: int | None, *, report_remote: bool = True) -> None:
                    nonlocal last_reported_bytes, last_reported_at, last_reported_phase
                    completed = max(0, int(current))
                    total_bytes = max(0, int(total)) if total is not None else None
                    if phase != last_reported_phase:
                        last_reported_bytes = 0
                        last_reported_at = 0.0
                        last_reported_phase = phase
                    self._set_status("running", progress={
                        "phase": phase, "completed_bytes": completed, "total_bytes": total_bytes,
                    })
                    now = time.monotonic()
                    if report_remote and (now - last_reported_at >= 1.0
                            or completed - last_reported_bytes >= 16 * 1024 * 1024
                            or (total_bytes is not None and completed >= total_bytes)):
                        try:
                            send_control_message(connection, {
                                "type": "progress", "job_id": job.job_id,
                                "phase": phase, "completed_bytes": completed,
                                "total_bytes": total_bytes,
                            })
                            last_reported_bytes = completed
                            last_reported_at = now
                        except (DeploymentControlError, OSError):
                            # Telemetry must never abort an otherwise safe local disk operation.
                            pass

                def progress(current: int, total: int | None) -> None:
                    report_progress(job.operation, current, total, report_remote=job.operation != "clone")

                def transfer_progress(current: int, total: int) -> None:
                    # Image bytes and control frames share one TCP stream. Keep
                    # transfer telemetry local; sending JSON here would corrupt
                    # the framed artifact payload in that same byte stream.
                    report_progress("transfer", current, total, report_remote=False)

                if job.transport == "multicast":
                    if job.operation != "restore" or job.multicast_group is None:
                        raise DeploymentControlError("multicast transport is supported for restore jobs only")
                    if multicast_receive_interface is None:
                        raise DeploymentControlError("multicast receive interface was not resolved before READY")
                    return execute_multicast_restore(
                        job, connection, approval,
                        repository=config.repository,
                        firewall=PXEFirewall(),
                        network_interface=multicast_receive_interface,
                        age_passphrase=operation_passphrase,
                        progress_callback=progress,
                        pre_write_callback=recheck_unattended_target if unattended else None,
                    )

                passphrase_for_job = (
                    operation_passphrase
                    if job.operation == "restore" or image_encrypt else None
                )
                return execute_client_image_job(
                    job, connection, approval,
                    repository=save_repository_path or config.repository,
                    age_passphrase=passphrase_for_job,
                    encrypt_image=image_encrypt,
                    compression=compression,
                    compression_level=level,
                    progress_callback=progress,
                    transfer_progress_callback=transfer_progress,
                    pre_write_callback=recheck_unattended_target if unattended else None,
                    direct_save=job.operation == "save" and job.repository_id is not None,
                    save_image_callback=save_image_callback,
                )

            execute_job.set_age_passphrase = set_age_passphrase
            execute_job.requires_age_passphrase = bool(image_encrypt)
            try:
                job, success, detail = join_deployment(
                    host, control_port or config.port,
                    mac_address=config.mac_address,
                    job_id=self.job_id,
                    prepare_local_target=prepare_local_target,
                    execute_job=execute_job,
                    timeout=86400, source_address=source_address,
                    network_interface=network_interface,
                    multicast_receive_interface=multicast_receive_interface,
                    multicast_firewall=PXEFirewall(),
                    image_encrypt=image_encrypt,
                )
                self._set_status(
                    "completed" if success else "failed",
                    success=success, detail=detail,
                )
                if success and job.post_action != "none":
                    action_error = execute_client_post_action(job.post_action)
                    if action_error:
                        self._set_status(
                            "completed", success=True,
                            detail=(detail + "; final action warning: " + action_error)[:1024],
                        )
            except DeploymentControlError as exc:
                message = str(exc)
                phase = "cancelled" if "cancelled" in message.lower() else "failed"
                self._set_status(phase, success=False, detail=message)
            except Exception as exc:
                self._set_status("failed", success=False, detail=str(exc))
            finally:
                if save_repository_lock_fd is not None:
                    os.close(save_repository_lock_fd)
                    save_repository_lock_fd = None
                if save_repository_temporary is not None:
                    save_repository_temporary.cleanup()
                    save_repository_temporary = None
                if operation_passphrase is not None:
                    operation_passphrase[:] = b"\x00" * len(operation_passphrase)
                    operation_passphrase = None
        except Exception as exc:
            self._set_status("failed", success=False, detail=str(exc))
        finally:
            try:
                if self.request_path.exists():
                    self.request_path.unlink()
            except OSError:
                pass
            if self._lock_fd is not None:
                os.close(self._lock_fd)
                self._lock_fd = None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Feclora persistent Client deployment service")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--mark-interrupted", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.mark_interrupted:
            mark_client_job_interrupted(args.job_id)
            return 0
        service = ClientDeploymentService(args.job_id)
        signal.signal(signal.SIGTERM, service._handle_signal)
        signal.signal(signal.SIGINT, service._handle_signal)
        service.run()
        return 0
    except Exception as exc:
        print(f"feclora Client service: {exc}", file=__import__("sys").stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
