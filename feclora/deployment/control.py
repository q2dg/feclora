"""Plain-TCP deployment control plane for an isolated deployment network.

Clients report their MAC address when joining. The Server checks it against
the active job and uses it for session identity and deduplication.
This module coordinates readiness and job arming, unicast image/clone transfers,
unicast image restore and remote clone orchestration. The Server opens
physical sources read-only; Client runtimes own destination writes and
read-back verification.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import math
import os
import posixpath
import secrets
import socket
import struct
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from feclora.deployment.artifact_transfer import (
    ImageTransferError, TRANSFER_IDLE_TIMEOUT_SECONDS, receive_image_set, send_image_set,
 )
from feclora.deployment.coordinator import (
    ClientState, CoordinatorError, DeploymentCoordinator, JobState,
)
from feclora.deployment.job import DeploymentJob, JobValidationError
from feclora.storage.image_manifest import ImageManifest, ManifestValidationError
from feclora.network.udpcast import UDPcastConfig, UDPcastError, send_multicast_artifact, verify_artifact_file
from feclora.network.firewall import PXEFirewallError
from feclora.network.connection import accept_tcp, connect_tcp
from feclora.network.interface_discovery import discover_interface_addresses
from feclora.network.udpcast import multicast_firewall_scope
from feclora.network.remote_clone import build_remote_clone_header, send_remote_disk

MAX_CONTROL_FRAME = 16 * 1024
_CONTROL_TYPES = {"hello", "inspect", "job", "ready", "start", "result", "cancel", "error", "transfer_offer", "transfer_ready", "progress", "multicast_probe", "multicast_listening", "multicast_received", "age_passphrase", "age_passphrase_received"}


class DeploymentControlError(RuntimeError):
    """A deployment control exchange failed."""


def _recv_exact(sock: Any, count: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < count:
        part = sock.recv(count - len(chunks))
        if not part:
            raise DeploymentControlError("peer closed the deployment control channel")
        chunks.extend(part)
    return bytes(chunks)


def send_control_message(sock: Any, payload: Mapping[str, Any]) -> None:
    if not isinstance(payload, Mapping) or payload.get("type") not in _CONTROL_TYPES:
        raise DeploymentControlError("invalid deployment control message type")
    try:
        encoded = json.dumps(dict(payload), sort_keys=True, separators=(",", ":"),
                             ensure_ascii=True, allow_nan=False).encode("ascii")
    except (TypeError, ValueError) as exc:
        raise DeploymentControlError(f"control message is not JSON serializable: {exc}") from exc
    if not encoded or len(encoded) > MAX_CONTROL_FRAME:
        raise DeploymentControlError("deployment control message exceeds the frame limit")
    sock.sendall(struct.pack("!I", len(encoded)) + encoded)


def _reject_json_constant(value: str) -> None:
    raise DeploymentControlError(f"non-standard JSON constant is not permitted: {value}")


def _parse_finite_json_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise DeploymentControlError("non-finite JSON number is not permitted")
    return parsed


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DeploymentControlError(f"duplicate control message field: {key}")
        result[key] = value
    return result


def receive_control_message(sock: Any, *, expected_type: str | None = None) -> dict[str, Any]:
    length = struct.unpack("!I", _recv_exact(sock, 4))[0]
    if not 1 <= length <= MAX_CONTROL_FRAME:
        raise DeploymentControlError("invalid deployment control frame length")
    try:
        payload = json.loads(
            _recv_exact(sock, length).decode("ascii"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_json_float,
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise DeploymentControlError(f"invalid deployment control JSON: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("type") not in _CONTROL_TYPES:
        raise DeploymentControlError("invalid deployment control message")
    if expected_type is not None and payload["type"] != expected_type:
        raise DeploymentControlError(
            f"expected {expected_type!r} control message, received {payload['type']!r}"
        )
    return payload


@dataclass(frozen=True)
class ReadyClient:
    mac_address: str
    target_description: str
    target_device: str | None = None

@dataclass(frozen=True)
class LocalTargetApproval:
    """Client-local target choice and typed confirmation; never serialized to Server."""
    device_path: str
    description: str
    confirmation: str


class DeploymentControlServer:
    """Single-job listener accepting Clients over plain TCP on the deployment LAN."""

    def __init__(
        self,
        coordinator: DeploymentCoordinator,
        *,
        firewall: Any = None,
        interface: str | None = None,
        progress_event_sink: Callable[[dict[str, Any]], None] | None = None,
        require_operation_passphrase: bool = False,
        pxe_admission_check: Callable[[str], bool] | None = None,
    ) -> None:
        self.coordinator = coordinator
        if firewall is not None and not interface:
            raise DeploymentControlError("firewall-scoped control service requires a selected interface")
        self.firewall = firewall
        self.interface = interface
        self._firewall_added: tuple[str, ...] = ()
        self._firewall_opened = False
        self._firewall_state_callback: Callable[[dict[str, Any] | None], None] | None = None
        self._sessions: dict[str, Any] = {}
        self._target_devices: dict[str, str] = {}
        self._client_image_encryption: dict[str, bool] = {}
        self._client_multicast_capability: dict[str, bool] = {}
        self._progress: dict[str, dict[str, Any]] = {}
        self._progress_event_sink = progress_event_sink
        self._last_persisted_progress: dict[str, dict[str, Any]] = {}
        self._server_progress: dict[str, Any] | None = None
        self._last_persisted_server_progress: dict[str, Any] | None = None
        self._pending_sockets: set[Any] = set()
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._listener = None
        self._listener_thread = None
        self.listener_errors: list[str] = []
        self._operation_passphrase: bytearray | None = None
        self.require_operation_passphrase = bool(require_operation_passphrase)
        self.pxe_admission_check = pxe_admission_check

    def operation_passphrase_required(self) -> bool:
        """Return whether this job actually needs an age passphrase."""
        if not getattr(self, "require_operation_passphrase", False):
            return False
        operation = self.coordinator.job.operation
        if operation == "restore":
            return True
        if operation == "save":
            with self._lock:
                client_encryption = getattr(self, "_client_image_encryption", {})
                values = {client_encryption.get(mac, False) for mac in self._sessions}
            if len(values) > 1:
                raise DeploymentControlError(
                    "all Clients in one save job must agree on symmetric image encryption"
                )
            return values == {True}
        return False
    def set_operation_passphrase(self, passphrase: str) -> None:
        """Keep one job-scoped symmetric age phrase in volatile coordinator memory."""
        if self.coordinator.job.operation not in {"save", "restore"}:
            raise DeploymentControlError("age passphrases apply only to image save/restore jobs")
        if (not isinstance(passphrase, str) or not passphrase
                or len(passphrase.encode("utf-8")) > 1024
                or any(char in passphrase for char in "\r\n\x00")):
            raise DeploymentControlError("age passphrase must be 1-1024 UTF-8 bytes without line breaks")
        with self._lock:
            if self._operation_passphrase is not None:
                raise DeploymentControlError("an age passphrase is already set for this deployment job")
            self._operation_passphrase = bytearray(passphrase.encode("utf-8"))

    def clear_operation_passphrase(self) -> None:
        """Best-effort overwrite and release the volatile job-scoped phrase."""
        with self._lock:
            phrase = self._operation_passphrase
            self._operation_passphrase = None
        if phrase is not None:
            phrase[:] = b"\x00" * len(phrase)

    @property
    def bound_address(self) -> tuple[str, int] | None:
        if self._listener is None:
            return None
        address = self._listener.getsockname()
        return str(address[0]), int(address[1])

    def start(
        self, host: str, port: int, *, backlog: int = 16,
        firewall_state_callback: Callable[[dict[str, Any] | None], None] | None = None,
    ) -> tuple[str, int]:
        """Bind a plain TCP control listener on the configured deployment network."""
        if self._listener is not None:
            raise DeploymentControlError("deployment control listener is already running")
        if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
            raise DeploymentControlError("deployment control port must be between 0 and 65535")
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError as exc:
            raise DeploymentControlError("control listener bind address must be an IPv4 address") from exc
        if not loopback and (self.firewall is None or not self.interface):
            raise DeploymentControlError("non-loopback control listeners require an interface-scoped firewalld manager")
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((host, port))
            listener.listen(backlog)
            listener.settimeout(1.0)
            if self.firewall is not None:
                port_spec = f"{listener.getsockname()[1]}/tcp"
                if self.firewall.is_open(self.interface):
                    self._firewall_added = self.firewall.add_ports(self.interface, [port_spec])
                else:
                    self.firewall.open(self.interface, [port_spec], include_tftp=False)
                    self._firewall_opened = True
                self._firewall_state_callback = firewall_state_callback
                if firewall_state_callback is not None:
                    firewall_state_callback({
                        "interface": self.interface,
                        "firewall": self.firewall.export_state(self.interface),
                        "opened_by_service": self._firewall_opened,
                        "added_ports": list(self._firewall_added),
                    })
        except Exception as exc:
            # Roll back every acquired resource independently. A failure while
            # closing the listener or restoring firewalld must not prevent the
            # remaining cleanup or hide the startup failure.
            cleanup_errors = []
            try:
                listener.close()
            except OSError as cleanup_exc:
                cleanup_errors.append(f"listener close failed: {cleanup_exc}")
            if self._firewall_added and self.firewall is not None:
                try:
                    self.firewall.remove_ports(self.interface, self._firewall_added)
                except Exception as cleanup_exc:
                    cleanup_errors.append(f"firewall port rollback failed: {cleanup_exc}")
                else:
                    self._firewall_added = ()
            if self._firewall_opened and self.firewall is not None:
                try:
                    self.firewall.close(self.interface)
                except Exception as cleanup_exc:
                    cleanup_errors.append(f"firewall zone rollback failed: {cleanup_exc}")
                else:
                    self._firewall_opened = False
            # Keep the persisted ownership record if any resource rollback
            # failed; startup recovery still needs to know what may be open.
            if not cleanup_errors and firewall_state_callback is not None:
                try:
                    firewall_state_callback(None)
                except Exception as cleanup_exc:
                    cleanup_errors.append(f"firewall state callback cleanup failed: {cleanup_exc}")
                else:
                    self._firewall_state_callback = None
            elif not cleanup_errors:
                self._firewall_state_callback = None
            for cleanup_error in cleanup_errors:
                self._record_listener_error(cleanup_error)
            raise DeploymentControlError(f"cannot bind deployment control listener: {exc}") from exc
        self._listener = listener
        self._stop_event.clear()
        self._listener_thread = threading.Thread(
            target=self._serve_listener, name="feclora-deployment-control", daemon=True,
        )
        try:
            self._listener_thread.start()
        except Exception as exc:
            self._listener_thread = None
            self._listener = None
            cleanup_errors = []
            try:
                listener.close()
            except OSError as cleanup_exc:
                cleanup_errors.append(f"listener close failed: {cleanup_exc}")
            if self._firewall_added and self.firewall is not None:
                try:
                    self.firewall.remove_ports(self.interface, self._firewall_added)
                except Exception as cleanup_exc:
                    cleanup_errors.append(f"firewall port rollback failed: {cleanup_exc}")
                else:
                    self._firewall_added = ()
            if self._firewall_opened and self.firewall is not None:
                try:
                    self.firewall.close(self.interface)
                except Exception as cleanup_exc:
                    cleanup_errors.append(f"firewall zone rollback failed: {cleanup_exc}")
                else:
                    self._firewall_opened = False
            if not cleanup_errors and self._firewall_state_callback is not None:
                try:
                    self._firewall_state_callback(None)
                except Exception as cleanup_exc:
                    cleanup_errors.append(f"firewall state callback cleanup failed: {cleanup_exc}")
                else:
                    self._firewall_state_callback = None
            elif not cleanup_errors:
                self._firewall_state_callback = None
            for cleanup_error in cleanup_errors:
                self._record_listener_error(cleanup_error)
            raise DeploymentControlError(
                f"cannot start deployment control listener: {exc}"
            ) from exc
        return self.bound_address  # type: ignore[return-value]

    def _record_listener_error(self, message: object) -> None:
        """Keep rejected connection failures from growing memory without bound."""
        with self._lock:
            self.listener_errors.append(str(message)[:512])
            if len(self.listener_errors) > 64:
                del self.listener_errors[:-64]

    def _serve_listener(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.accept_ready_client(self._listener)
            except (socket.timeout, TimeoutError):
                continue
            except OSError as exc:
                if not self._stop_event.is_set():
                    self._record_listener_error(exc)
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._record_listener_error(exc)

    def stop(self) -> None:
        """Stop accepting peers and close pending and established control sessions."""
        self.clear_operation_passphrase()
        self._stop_event.set()
        if self._listener is not None:
            try:
                self._listener.close()
            except OSError:
                pass
            self._listener = None
        with self._lock:
            pending = tuple(self._pending_sockets)
            self._pending_sockets.clear()
        for pending_socket in pending:
            try:
                pending_socket.close()
            except OSError:
                pass
        if self._listener_thread is not None:
            listener_thread = self._listener_thread
            listener_thread.join(timeout=3)
            if listener_thread.is_alive():
                error = DeploymentControlError(
                    "control listener thread did not stop within 3 seconds"
                )
                self._record_listener_error(str(error))
                # Keep the thread reference and firewall ownership intact so a
                # later stop() can retry after the blocked operation unwinds.
                raise error
            self._listener_thread = None
        with self._lock:
            sessions = tuple(self._sessions.items())
            self._sessions.clear()
            getattr(self, "_client_multicast_capability", {}).clear()
        for mac, connection in sessions:
            try:
                record = next((item for item in self.coordinator.clients() if item.mac_address == mac), None)
                if record is not None and record.state not in {
                    ClientState.SUCCEEDED, ClientState.FAILED, ClientState.DISCONNECTED,
                }:
                    self.coordinator.disconnect_client(mac, "Server control service stopped")
            except CoordinatorError:
                pass
            try:
                connection.close()
            except OSError:
                pass
        cleanup_errors = []
        if self.firewall is not None and self.interface:
            if self._firewall_added:
                try:
                    self.firewall.remove_ports(self.interface, self._firewall_added)
                except Exception as exc:
                    cleanup_errors.append(exc)
                    self._record_listener_error(f"firewall port cleanup failed: {exc}")
                else:
                    self._firewall_added = ()
            if self._firewall_opened:
                try:
                    self.firewall.close(self.interface)
                except Exception as exc:
                    cleanup_errors.append(exc)
                    self._record_listener_error(f"firewall zone cleanup failed: {exc}")
                else:
                    self._firewall_opened = False
        callback = self._firewall_state_callback
        if cleanup_errors:
            # Keep the persisted ownership record while any firewall resource
            # may still be active; recovery needs the original ownership data.
            raise DeploymentControlError(
                f"control firewall cleanup failed: {cleanup_errors[0]}"
            ) from cleanup_errors[0]
        if callback is not None:
            try:
                callback(None)
            except Exception as exc:
                # Retain the callback so a later stop() can retry clearing
                # the durable ownership record after persistence recovers.
                self._record_listener_error(f"firewall state cleanup failed: {exc}")
                raise DeploymentControlError(
                    f"could not clear persisted firewall ownership state: {exc}"
                ) from exc
        self._firewall_state_callback = None

    def accept_ready_client(self, listener: Any) -> ReadyClient | None:
        accepted, _address = listener.accept()
        connection = None
        registered_mac = None
        with self._lock:
            # stop() sets the event before taking this lock and draining the
            # pending set. This closes the accept-vs-stop race without leaving
            # a newly accepted socket outside shutdown's ownership.
            if self._stop_event.is_set():
                accepted.close()
                return None
            self._pending_sockets.add(accepted)
        try:
            accepted.settimeout(30)
            connection = accept_tcp(accepted, io_timeout=120)
            with self._lock:
                self._pending_sockets.discard(accepted)
                if self._stop_event.is_set():
                    connection.close()
                    return None
                self._pending_sockets.add(connection)
            connection.settimeout(120)
            hello = receive_control_message(connection)
            hello_type = hello.get("type") if isinstance(hello, dict) else None
            expected_hello_fields = (
                {"type", "job_id", "mac_address"}
                if hello_type == "inspect"
                else {"type", "job_id", "mac_address", "image_encrypt"}
            )
            if set(hello) != expected_hello_fields:
                raise DeploymentControlError("client hello contains missing or unknown fields")
            image_encrypt = hello.get("image_encrypt", False)
            if (not isinstance(image_encrypt, bool)
                    or (self.coordinator.job.operation != "save" and image_encrypt)):
                raise DeploymentControlError("Client image encryption selection is invalid for this job")
            mac = hello["mac_address"]
            if (not isinstance(mac, str) or len(mac) > 32
                    or hello["job_id"] != self.coordinator.job.job_id):
                raise DeploymentControlError("client hello does not match the active deployment job")
            mac = mac.lower()
            if not self.coordinator.job.authorizes_client(mac):
                raise DeploymentControlError("Client MAC address is invalid for this deployment job")
            admitted_before_close = False
            if getattr(self.coordinator.job, "boot_method", "iso") == "pxe":
                if self.pxe_admission_check is None:
                    raise DeploymentControlError("PXE Client admission ledger is unavailable")
                try:
                    admitted_before_close = bool(self.pxe_admission_check(mac))
                except Exception as exc:
                    raise DeploymentControlError(f"cannot verify PXE admission ledger: {exc}") from exc
                if not admitted_before_close:
                    raise DeploymentControlError("PXE Client has not been admitted by the active boot window")
            if hello["type"] == "inspect":
                if self.coordinator.state.value != "created":
                    raise DeploymentControlError("Server job no longer accepts Client inspection or admission")
                send_control_message(connection, {
                    "type": "job", "job": self.coordinator.job.to_dict(),
                })
                connection.close()
                with self._lock:
                    self._pending_sockets.discard(connection)
                return None
            if hello["type"] != "hello":
                raise DeploymentControlError("client message must be hello or inspect")
            if getattr(self.coordinator.job, "boot_method", "iso") == "pxe":
                self.coordinator.register_client(mac, admitted_before_close=admitted_before_close)
            else:
                self.coordinator.register_client(mac)
            registered_mac = mac
            send_control_message(connection, {
                "type": "job", "job": self.coordinator.job.to_dict(),
            })
            ready = receive_control_message(connection, expected_type="ready")
            expected_fields = {"type", "job_id", "target_description", "locally_authorized", "multicast_capable"}
            if self.coordinator.job.operation == "clone":
                expected_fields.add("target_device")
            if set(ready) != expected_fields:
                raise DeploymentControlError("client readiness contains missing or unknown fields")
            description = ready["target_description"]
            target_device = ready.get("target_device")
            if (ready["job_id"] != self.coordinator.job.job_id
                    or ready["locally_authorized"] is not True
                    or not isinstance(ready["multicast_capable"], bool)
                    or (getattr(self.coordinator.job, "transport", "unicast") == "multicast"
                        and ready["multicast_capable"] is not True)
                    or not isinstance(description, str) or not description
                    or len(description) > 256 or "/dev/" in description or any(ord(c) < 32 for c in description)):
                raise DeploymentControlError("client has not supplied valid local target authorization")
            if self.coordinator.job.operation == "clone" and (
                not isinstance(target_device, str) or not target_device.startswith("/dev/")
                or len(target_device) > 256 or posixpath.normpath(target_device) != target_device
                or "//" in target_device or any(ord(c) < 32 for c in target_device)
            ):
                raise DeploymentControlError("Client clone target device path is invalid")
            with self._lock:
                if self._stop_event.is_set():
                    raise DeploymentControlError("Server control service stopped during Client admission")
                self._pending_sockets.discard(connection)
                self._sessions[mac] = connection
                self._client_image_encryption[mac] = image_encrypt
                if not hasattr(self, "_client_multicast_capability"):
                    self._client_multicast_capability = {}
                self._client_multicast_capability[mac] = ready["multicast_capable"]
                if target_device is not None:
                    self._target_devices[mac] = target_device
                self.coordinator.mark_ready(mac)
                # mark_ready() may race with stop() after the pre-registration
                # check above. Recheck while still holding the session lock so
                # shutdown cannot leave a READY client registered after it began.
                if self._stop_event.is_set():
                    raise DeploymentControlError("Server control service stopped during Client admission")
                registered_mac = mac
            return ReadyClient(mac, description, target_device)
        except Exception as exc:
            with self._lock:
                self._pending_sockets.discard(accepted)
                if connection is not None:
                    self._pending_sockets.discard(connection)
                if registered_mac is not None and self._sessions.get(registered_mac) is connection:
                    self._sessions.pop(registered_mac, None)
                    self._client_image_encryption.pop(registered_mac, None)
                    getattr(self, "_client_multicast_capability", {}).pop(registered_mac, None)
                    self._target_devices.pop(registered_mac, None)
            if registered_mac is not None:
                try:
                    self.coordinator.disconnect_client(registered_mac, f"control handshake failed: {exc}")
                except CoordinatorError:
                    pass
            if connection is not None:
                try:
                    connection.close()
                except OSError:
                    pass
            else:
                try:
                    accepted.close()
                except OSError:
                    pass
            raise

    def arm_and_start(self, *, transport: str | None = None) -> tuple[str, ...]:
        """Deliver the job phrase to every READY Client before arming any writes."""
        started: list[str] = []
        with self._lock:
            sessions = tuple(self._sessions.items())
            phrase = getattr(self, "_operation_passphrase", None)
            phrase_bytes = bytes(phrase) if phrase is not None else None
            enforce_phrase = self.operation_passphrase_required()
        if enforce_phrase and phrase_bytes is None:
            raise DeploymentControlError("an operation-scoped age passphrase is required before starting encrypted image jobs")
        if not enforce_phrase and phrase_bytes is not None:
            raise DeploymentControlError("an age passphrase was supplied for an unencrypted image job")
        try:
            if phrase_bytes is not None:
                decoded = phrase_bytes.decode("utf-8")
                for mac, connection in sessions:
                    send_control_message(connection, {
                        "type": "age_passphrase", "job_id": self.coordinator.job.job_id,
                        "passphrase": decoded,
                    })
                    acknowledgement = receive_control_message(
                        connection, expected_type="age_passphrase_received",
                    )
                    if (set(acknowledgement) != {"type", "job_id"}
                            or acknowledgement.get("job_id") != self.coordinator.job.job_id):
                        raise DeploymentControlError(
                            f"Client {mac} did not acknowledge the job age passphrase"
                        )
            self.coordinator.arm()
        except Exception:
            self.clear_operation_passphrase()
            with self._lock:
                failed_sessions = tuple(self._sessions.items())
                self._sessions.clear()
                getattr(self, "_client_multicast_capability", {}).clear()
            for failed_mac, failed_socket in failed_sessions:
                try:
                    self.coordinator.disconnect_client(
                        failed_mac, "age passphrase delivery failed; job was not armed",
                    )
                except CoordinatorError:
                    pass
                try:
                    failed_socket.close()
                except OSError:
                    pass
            raise
        finally:
            phrase_bytes = None
        for mac, connection in sessions:
            try:
                self.coordinator.mark_running(mac)
                start_message = {
                    "type": "start", "job_id": self.coordinator.job.job_id,
                    "operation": self.coordinator.job.operation,
                    "image_id": self.coordinator.job.image_id,
                }
                if transport is not None:
                    if transport not in {"unicast", "multicast"}:
                        raise DeploymentControlError("negotiated transport must be unicast or multicast")
                    start_message["transport"] = transport
                send_control_message(connection, start_message)
                started.append(mac)
            except (OSError, DeploymentControlError, CoordinatorError) as exc:
                try:
                    self.coordinator.disconnect_client(mac, f"could not start client: {exc}")
                except CoordinatorError:
                    pass
                connection.close()
        return tuple(started)

    def _running_session(self, mac_address: str, operation: str) -> Any:
        if self.coordinator.job.operation != operation:
            raise DeploymentControlError(f"job operation must be {operation!r}")
        record = next(
            (item for item in self.coordinator.clients() if item.mac_address == mac_address.lower()),
            None,
        )
        if record is None or record.state is not ClientState.RUNNING:
            raise DeploymentControlError("client must be READY and STARTed before image transfer")
        with self._lock:
            connection = self._sessions.get(mac_address.lower())
        if connection is None:
            raise DeploymentControlError("client has no active control session")
        return connection

    def _record_client_progress(self, mac_address: str, message: dict[str, Any]) -> None:
        """Validate and retain a progress frame received on the plain TCP session."""
        expected = {"type", "job_id", "phase", "completed_bytes", "total_bytes"}
        if set(message) != expected or message.get("type") != "progress":
            raise DeploymentControlError("client progress frame has missing or unknown fields")
        if message.get("job_id") != self.coordinator.job.job_id:
            raise DeploymentControlError("client progress belongs to another deployment job")
        if message.get("phase") not in {"save", "restore", "clone", "transfer"}:
            raise DeploymentControlError("client progress phase is invalid")
        if message["phase"] != "transfer" and message["phase"] != self.coordinator.job.operation:
            raise DeploymentControlError("client disk-I/O progress phase does not match the deployment operation")
        completed = message.get("completed_bytes")
        total = message.get("total_bytes")
        if (isinstance(completed, bool) or not isinstance(completed, int) or completed < 0
                or (total is not None and (
                    isinstance(total, bool) or not isinstance(total, int)
                    or total < 0 or completed > total
                ))):
            raise DeploymentControlError("client progress byte counters are invalid")
        mac = mac_address.lower()
        record = next((item for item in self.coordinator.clients() if item.mac_address == mac), None)
        if record is None or record.state is not ClientState.RUNNING:
            raise DeploymentControlError("progress is accepted only on a running Client session for this job")
        now = time.monotonic()
        with self._lock:
            previous = self._progress.get(mac)
            if (previous is not None and previous["phase"] == message["phase"]
                    and completed < previous["completed_bytes"]):
                raise DeploymentControlError("Client progress byte counter moved backwards")
            rate = 0.0
            if (previous is not None and previous["phase"] == message["phase"]
                    and now > previous["monotonic"]):
                rate = (completed - previous["completed_bytes"]) / (now - previous["monotonic"])
            updated_at = datetime.now(timezone.utc).isoformat()
            snapshot = {
                "phase": message["phase"], "completed_bytes": completed,
                "total_bytes": total, "bytes_per_second": round(rate, 1),
                "updated_at": updated_at,
            }
            progress_sink = getattr(self, "_progress_event_sink", None)
            last_persisted = getattr(self, "_last_persisted_progress", {})
            previous_saved = last_persisted.get(mac)
            should_persist = (
                progress_sink is not None
                and (
                    previous_saved is None
                    or previous_saved["phase"] != snapshot["phase"]
                    or previous_saved["total_bytes"] != total
                    or completed - previous_saved["completed_bytes"] >= 1024 * 1024
                    or now - previous_saved["monotonic"] >= 5.0
                    or (
                        total is not None and completed == total
                        and previous_saved["completed_bytes"] != completed
                    )
                )
            )
            if should_persist:
                try:
                    progress_sink({
                        "timestamp": updated_at,
                        "job_id": self.coordinator.job.job_id,
                        "event": "client_progress",
                        "job_state": self.coordinator.state.value,
                        "client_mac": mac,
                        "client_state": ClientState.RUNNING.value,
                        "progress": snapshot,
                    })
                except Exception as exc:
                    raise DeploymentControlError(f"could not persist Client progress snapshot: {exc}") from exc
                last_persisted[mac] = {**snapshot, "monotonic": now}
                self._last_persisted_progress = last_persisted
            self._progress[mac] = {**snapshot, "monotonic": now}

    def client_progress(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {
                mac: {key: value for key, value in item.items() if key != "monotonic"}
                for mac, item in self._progress.items()
            }

    def _record_transfer_failure(self, mac_address: str, detail: str) -> None:
        try:
            self.coordinator.report_result(mac_address, success=False, detail=detail[:512])
        except CoordinatorError:
            try:
                self.coordinator.disconnect_client(mac_address, detail[:512])
            except CoordinatorError:
                pass
        with self._lock:
            connection = self._sessions.get(mac_address.lower())
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass

    def send_restore_image(
        self,
        mac_address: str,
        repository: str,
        manifest_path: str,
    ) -> ImageManifest:
        """Send an image set to one running restore Client."""
        connection = self._running_session(mac_address, "restore")
        try:
            connection.settimeout(TRANSFER_IDLE_TIMEOUT_SECONDS)
            send_control_message(connection, {
                "type": "transfer_offer", "job_id": self.coordinator.job.job_id,
                "image_id": self.coordinator.job.image_id,
            })
            def report_transfer_progress(completed: int, total: int) -> None:
                # This callback runs on the Server while it sends the image
                # payload. Persist it through the existing journal boundary;
                # never inject telemetry frames into the TCP artifact stream.
                self._record_client_progress(mac_address, {
                    "type": "progress",
                    "job_id": self.coordinator.job.job_id,
                    "phase": "transfer",
                    "completed_bytes": completed,
                    "total_bytes": total,
                })

            return send_image_set(
                connection, repository, manifest_path,
                expected_image_id=self.coordinator.job.image_id,
                progress_callback=report_transfer_progress,
            )
        except (ImageTransferError, OSError, DeploymentControlError) as exc:
            self._record_transfer_failure(mac_address, f"restore image transfer failed: {exc}")
            if isinstance(exc, DeploymentControlError):
                raise
            raise DeploymentControlError(f"restore image transfer failed: {exc}") from exc

    def receive_saved_image(
        self,
        mac_address: str,
        repository: str,
        *,
        on_received: Callable[[str], None] | None = None,
    ) -> str:
        """Receive an image set from one running save Client."""
        connection = self._running_session(mac_address, "save")
        try:
            connection.settimeout(TRANSFER_IDLE_TIMEOUT_SECONDS)
            transfer = receive_control_message(connection)
            while transfer.get("type") == "progress":
                self._record_client_progress(mac_address, transfer)
                transfer = receive_control_message(connection)
            if transfer.get("type") == "result":
                if (set(transfer) != {"type", "job_id", "success", "detail"}
                        or transfer.get("job_id") != self.coordinator.job.job_id
                        or transfer.get("success") is not False
                        or not isinstance(transfer.get("detail"), str)
                        or len(transfer["detail"]) > 512):
                    raise DeploymentControlError("client failure result is invalid")
                self.coordinator.report_result(
                    mac_address, success=transfer["success"], detail=transfer["detail"],
                )
                return ""
            direct_repository = self.coordinator.job.repository_id is not None
            expected_transfer_fields = (
                {"type", "job_id", "image_id", "direct_repository"}
                if direct_repository else {"type", "job_id", "image_id"}
            )
            if (set(transfer) != expected_transfer_fields
                    or transfer.get("type") != "transfer_ready"
                    or transfer.get("job_id") != self.coordinator.job.job_id
                    or transfer.get("image_id") != self.coordinator.job.image_id
                    or (direct_repository and transfer.get("direct_repository") is not True)):
                raise DeploymentControlError("client image-transfer readiness is not bound to this job")
            if direct_repository:
                return ""
            expected_type = {"disk": "disk", "partition": "partition", "logical_volume": "logical_volume"}[self.coordinator.job.target_type]
            manifest_path = receive_image_set(
                connection, repository,
                expected_image_id=self.coordinator.job.image_id,
                expected_image_type=expected_type,
            )
            if on_received is not None:
                try:
                    on_received(manifest_path)
                except Exception as exc:
                    raise DeploymentControlError(f"received image could not be committed to its destination repository: {exc}") from exc
            return manifest_path
        except (ImageTransferError, OSError, DeploymentControlError) as exc:
            self._record_transfer_failure(mac_address, f"saved image transfer failed: {exc}")
            if isinstance(exc, DeploymentControlError):
                raise
            raise DeploymentControlError(f"saved image transfer failed: {exc}") from exc

    def run_one_client_job(
        self,
        repository: str,
        *,
        manifest_path: str | None = None,
        result_timeout: float = 86400,
        saved_image_callback: Callable[[str], None] | None = None,
    ) -> dict[str, str]:
        """Arm and run one unicast save/restore job end to end."""
        if self.coordinator.job.transport != "unicast":
            raise DeploymentControlError("run_one_client_job only accepts unicast jobs")
        clients = self.coordinator.clients()
        if len(clients) != 1 or clients[0].state is not ClientState.READY:
            raise DeploymentControlError("initial unicast runtime requires exactly one selected READY Client")
        mac = clients[0].mac_address
        if self.coordinator.job.operation == "restore" and not manifest_path:
            raise DeploymentControlError("restore job requires an image manifest path")
        started = self.arm_and_start()
        if started != (mac,):
            return self.collect_results(timeout=result_timeout)
        try:
            if self.coordinator.job.operation == "restore":
                self.send_restore_image(
                    mac, repository, manifest_path,
                )
            else:
                self.receive_saved_image(
                    mac, repository, on_received=saved_image_callback,
                )
        except (DeploymentControlError, ImageTransferError):
            # The transfer method records a terminal failed result and closes
            # the session; collect_results returns that recorded state.
            pass
        return self.collect_results(timeout=result_timeout)

    def run_unicast_restore_job(
        self,
        repository: str,
        manifest_path: str,
        *,
        result_timeout: float = 86400,
        max_concurrent_transfers: int = 4,
        negotiated_transport: str | None = None,
    ) -> dict[str, str]:
        """Restore one image to multiple READY Clients using independent unicast streams.

        The concurrency limit bounds simultaneous repository reads and network
        senders. Every Client has its own TCP session and terminal result; a
        failed transfer does not cancel the other Clients.
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        job = self.coordinator.job
        if job.operation != "restore" or (
                job.transport != "unicast" and not (
                    job.transport == "auto" and negotiated_transport == "unicast"
                )
        ):
            raise DeploymentControlError("unicast restore runtime requires a negotiated unicast restore job")
        if not manifest_path:
            raise DeploymentControlError("restore job requires an image manifest path")
        if (isinstance(max_concurrent_transfers, bool)
                or not isinstance(max_concurrent_transfers, int)
                or not 1 <= max_concurrent_transfers <= 32):
            raise DeploymentControlError("max_concurrent_transfers must be between 1 and 32")
        clients = [
            item for item in self.coordinator.clients()
            if item.state is ClientState.READY
        ]
        if len(clients) < job.minimum_ready_clients:
            raise DeploymentControlError(
                f"unicast restore requires at least {job.minimum_ready_clients} READY Client(s)"
            )
        if any(not job.authorizes_client(item.mac_address) for item in clients):
            raise DeploymentControlError("unicast restore includes a Client outside the job allowlist")

        selected_transport = negotiated_transport if job.transport == "auto" else None
        started = self.arm_and_start(transport=selected_transport)
        if not started:
            return self.collect_results(timeout=result_timeout)
        with self._lock:
            unavailable = [
                mac for mac in started
                if self._sessions.get(mac) is None
            ]
        for mac in unavailable:
            self._record_transfer_failure(mac, "unicast restore control session is unavailable")

        active = [mac for mac in started if mac not in unavailable]
        if active:
            workers = min(max_concurrent_transfers, len(active))
            with ThreadPoolExecutor(
                max_workers=workers, thread_name_prefix="feclora-unicast-restore",
            ) as pool:
                futures = {
                    pool.submit(self.send_restore_image, mac, repository, manifest_path): mac
                    for mac in active
                }
                for future in as_completed(futures):
                    mac = futures[future]
                    try:
                        future.result()
                    except (DeploymentControlError, ImageTransferError, OSError):
                        # send_restore_image has already recorded these failures.
                        # Keep processing the remaining independent unicast streams.
                        pass
                    except Exception as exc:
                        # Isolate unexpected per-session failures to this Client.
                        self._record_transfer_failure(
                            mac, f"unicast restore transfer failed: {exc}",
                        )
        return self.collect_results(timeout=result_timeout)

    def run_auto_restore_job(
        self, repository: str, manifest_path: str, *,
        udpcast_config: UDPcastConfig, result_timeout: float = 86400,
    ) -> dict[str, str]:
        """Negotiate multicast only when every READY Client passes a live receive probe."""
        job = self.coordinator.job
        if job.operation != "restore" or job.transport != "auto":
            raise DeploymentControlError("automatic transport negotiation requires an auto restore job")
        clients = [
            item for item in self.coordinator.clients()
            if item.state is ClientState.READY
        ]
        if len(clients) < job.minimum_ready_clients:
            raise DeploymentControlError(
                f"automatic restore requires at least {job.minimum_ready_clients} READY Client(s)"
            )
        with self._lock:
            capabilities = getattr(self, "_client_multicast_capability", {})
            capable = all(capabilities.get(item.mac_address, False) for item in clients)
        if len(clients) == 1 or not capable:
            return self.run_unicast_restore_job(
                repository, manifest_path, result_timeout=result_timeout,
                negotiated_transport="unicast",
            )
        return self.run_multicast_restore_job(
            repository, manifest_path, udpcast_config=udpcast_config,
            result_timeout=result_timeout,
        )

    def run_remote_clone_job(
        self,
        *,
        operation_log_path: str | None = None,
        result_timeout: float = 86400,
    ) -> dict[str, str]:
        """Clone one Server-local source to every READY Client over independent TCP sessions.

        Transfers are deliberately serialized on the Server so the source disk is
        read by only one sender at a time. Each Client retains its own local target
        approval and read-back verification; one failed receiver does not suppress
        attempts to the other already-authorized receivers.
        """
        job = self.coordinator.job
        if job.operation != "clone" or job.transport != "unicast":
            raise DeploymentControlError("remote clone requires a unicast clone job")
        clients = [
            item for item in self.coordinator.clients()
            if item.state is ClientState.READY
        ]
        if len(clients) < job.minimum_ready_clients:
            raise DeploymentControlError(
                f"remote clone requires at least {job.minimum_ready_clients} READY Client(s)"
            )
        if any(not job.authorizes_client(item.mac_address) for item in clients):
            raise DeploymentControlError("remote clone includes a Client outside the job allowlist")
        if not job.source_device:
            raise DeploymentControlError("clone job has no approved Server source device")

        transfers: dict[str, tuple[Any, Any]] = {}
        with self._lock:
            for record in clients:
                mac = record.mac_address
                target_device = self._target_devices.get(mac)
                connection = self._sessions.get(mac)
                if not target_device or connection is None:
                    raise DeploymentControlError(
                        f"Client {mac} clone target approval or control session is unavailable"
                    )
                header = build_remote_clone_header(
                    job.source_device, target_device, device_type=job.target_type,
                )
                transfers[mac] = (connection, header)

        started = self.arm_and_start()
        if set(started) != set(transfers):
            for mac in started:
                self._record_transfer_failure(
                    mac, "remote clone start fan-out was incomplete; no Client received a data stream",
                )
            return self.collect_results(timeout=result_timeout)

        for mac in sorted(started):
            connection, header = transfers[mac]
            try:
                def report_progress(completed: int, total: int, *, client_mac: str = mac) -> None:
                    now = time.monotonic()
                    with self._lock:
                        previous = self._progress.get(client_mac)
                        rate = 0.0
                        if (previous and previous.get("phase") == "clone"
                                and now > previous.get("monotonic", now)):
                            rate = max(
                                0.0,
                                (completed - previous["completed_bytes"])
                                / (now - previous["monotonic"]),
                            )
                        updated_at = datetime.now(timezone.utc).isoformat()
                        snapshot = {
                            "phase": "clone", "completed_bytes": completed,
                            "total_bytes": total, "bytes_per_second": round(rate, 1),
                            "updated_at": updated_at,
                        }
                        progress_sink = getattr(self, "_progress_event_sink", None)
                        last_persisted = getattr(self, "_last_persisted_progress", {})
                        previous_saved = last_persisted.get(client_mac)
                        should_persist = (
                            progress_sink is not None
                            and (
                                previous_saved is None
                                or previous_saved["phase"] != "clone"
                                or previous_saved["total_bytes"] != total
                                or completed - previous_saved["completed_bytes"] >= 1024 * 1024
                                or now - previous_saved["monotonic"] >= 5.0
                                or (total is not None and completed == total
                                    and previous_saved["completed_bytes"] != completed)
                            )
                        )
                        if should_persist:
                            try:
                                progress_sink({
                                    "timestamp": updated_at,
                                    "job_id": job.job_id,
                                    "event": "client_progress",
                                    "job_state": self.coordinator.state.value,
                                    "client_mac": client_mac,
                                    "client_state": ClientState.RUNNING.value,
                                    "progress": snapshot,
                                })
                            except Exception as exc:
                                raise DeploymentControlError(
                                    f"could not persist physical clone progress: {exc}"
                                ) from exc
                            last_persisted[client_mac] = {**snapshot, "monotonic": now}
                            self._last_persisted_progress = last_persisted
                        self._progress[client_mac] = {**snapshot, "monotonic": now}

                kwargs: dict[str, Any] = {
                    "source_path": job.source_device,
                    "confirmation": f"READ {job.source_device}",
                    "progress_callback": report_progress,
                }
                if operation_log_path is not None:
                    kwargs["operation_log_path"] = operation_log_path
                send_remote_disk(connection, header, **kwargs)
            except Exception as exc:
                self._record_transfer_failure(
                    mac, f"remote {job.target_type} clone failed: {exc}",
                )
            finally:
                with self._lock:
                    current = self._progress.get(mac)
                    if current is not None:
                        current.pop("monotonic", None)
        return self.collect_results(timeout=result_timeout)


    def _verify_multicast_receivers(
        self, config: UDPcastConfig, *, allow_fallback: bool = False,
    ) -> tuple[str, ...]:
        """Prove every READY Client receives a real multicast datagram before arming."""
        job = self.coordinator.job
        if not self.interface or config.interface != self.interface or self.firewall is None:
            if allow_fallback:
                return ()
            raise DeploymentControlError("multicast probe requires the Server's selected interface-scoped firewall")
        try:
            addresses = discover_interface_addresses(config.interface)
            local_address = next((item.address for item in addresses
                                  if ipaddress.ip_address(item.address).version == 4), None)
        except Exception as exc:
            if allow_fallback:
                return ()
            raise DeploymentControlError(f"cannot resolve Server IPv4 address for multicast probe: {exc}") from exc
        if not local_address:
            if allow_fallback:
                return ()
            raise DeploymentControlError("Server multicast interface has no IPv4 address")
        probe_port = config.portbase + 2 if config.portbase <= 65533 else config.portbase - 2
        with self._lock:
            sessions = tuple(
                (mac, self._sessions[mac]) for mac in sorted(self._sessions)
                if any(record.mac_address == mac and record.state is ClientState.READY
                       for record in self.coordinator.clients())
            )
        nonce = secrets.token_hex(24)
        added_ports: tuple[str, ...] = ()
        listening: list[tuple[str, Any]] = []
        verified: list[str] = []

        def drop_failed_session(mac: str, connection: Any, detail: str) -> None:
            try:
                self.coordinator.disconnect_client(mac, detail[:512])
            except CoordinatorError:
                pass
            with self._lock:
                self._sessions.pop(mac, None)
                getattr(self, "_client_multicast_capability", {}).pop(mac, None)
            try:
                connection.close()
            except OSError:
                pass

        try:
            try:
                firewall_open = self.firewall.is_open(self.interface)
            except Exception:
                if allow_fallback:
                    return ()
                raise
            if not firewall_open:
                if allow_fallback:
                    return ()
                raise DeploymentControlError("Server firewall zone is not active for the selected multicast interface")
            try:
                added_ports = self.firewall.add_ports(self.interface, [f"{probe_port}/udp"])
            except Exception:
                if allow_fallback:
                    return ()
                raise
            for mac, connection in sessions:
                try:
                    connection.settimeout(min(30, max(2, config.max_wait_seconds)))
                    send_control_message(connection, {
                        "type": "multicast_probe", "job_id": job.job_id,
                        "group": job.multicast_group, "port": probe_port, "nonce": nonce,
                    })
                    response = receive_control_message(connection, expected_type="multicast_listening")
                    if (set(response) != {"type", "job_id", "nonce", "ready"}
                            or response.get("job_id") != job.job_id
                            or response.get("nonce") != nonce
                            or not isinstance(response.get("ready"), bool)):
                        raise DeploymentControlError("Client multicast listener acknowledgement is invalid")
                    if response["ready"]:
                        listening.append((mac, connection))
                    elif not allow_fallback:
                        drop_failed_session(mac, connection, "Client could not join the multicast probe")
                except Exception as exc:
                    drop_failed_session(mac, connection, f"multicast listener setup failed: {exc}")
                    if allow_fallback:
                        raise DeploymentControlError(
                            f"multicast probe control session for Client {mac} was lost; refusing unsafe TCP fallback"
                        ) from exc
            if listening:
                sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                try:
                    sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_address))
                    sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, config.ttl)
                    sender.sendto(nonce.encode("ascii"), (job.multicast_group, probe_port))
                except OSError:
                    if not allow_fallback:
                        raise
                finally:
                    sender.close()
            listening_macs = {mac for mac, _connection in listening}
            for mac, connection in sessions:
                if mac not in self._sessions:
                    continue
                try:
                    response = receive_control_message(connection, expected_type="multicast_received")
                    if (set(response) != {"type", "job_id", "nonce", "received"}
                            or response.get("job_id") != job.job_id
                            or response.get("nonce") != nonce
                            or not isinstance(response.get("received"), bool)):
                        raise DeploymentControlError("Client multicast reception acknowledgement is invalid")
                    if response["received"] and mac in listening_macs:
                        verified.append(mac)
                    elif not allow_fallback:
                        drop_failed_session(mac, connection, "Client did not receive the multicast probe")
                except Exception as exc:
                    drop_failed_session(mac, connection, f"multicast reception acknowledgement failed: {exc}")
                    if allow_fallback:
                        raise DeploymentControlError(
                            f"multicast probe control session for Client {mac} was lost; refusing unsafe TCP fallback"
                        ) from exc
            if allow_fallback and len(verified) != len(sessions):
                # Explicit negative acknowledgements leave every TCP session READY.
                return ()
            if len(verified) < job.minimum_ready_clients:
                raise DeploymentControlError(
                    f"only {len(verified)} Client(s) received the multicast probe; "
                    f"{job.minimum_ready_clients} are required; restoration was not started"
                )
            return tuple(verified)
        finally:
            if added_ports:
                self.firewall.remove_ports(self.interface, added_ports)

    def run_multicast_restore_job(
        self,
        repository: str,
        manifest_path: str,
        *,
        udpcast_config: UDPcastConfig,
        result_timeout: float = 86400,
    ) -> dict[str, str]:
        """Restore one image to READY Clients over UDPcast."""
        job = self.coordinator.job
        if job.transport not in {"multicast", "auto"} or job.operation != "restore":
            raise DeploymentControlError("multicast runtime supports restore jobs only")
        expected_interface = (
            self.interface
            if job.boot_method == "pxe" and job.network_interface == "auto"
            else job.network_interface
        )
        if (not expected_interface or udpcast_config.interface != expected_interface
                or udpcast_config.data_group != job.multicast_group
                or udpcast_config.portbase != job.multicast_port):
            raise DeploymentControlError("UDPcast configuration does not match the job's resolved Server interface and multicast settings")
        clients = [
            item for item in self.coordinator.clients()
            if item.state is ClientState.READY
        ]
        if len(clients) < job.minimum_ready_clients:
            raise DeploymentControlError(
                f"multicast restore requires at least {job.minimum_ready_clients} READY Client(s)"
            )
        if any(not job.authorizes_client(item.mac_address) for item in clients):
            raise DeploymentControlError("multicast restore includes a Client outside the job allowlist")
        if udpcast_config.min_receivers != job.minimum_ready_clients:
            raise DeploymentControlError("UDPcast receiver threshold must match the deployment start policy")
        try:
            with open(manifest_path, "rb") as stream:
                manifest_bytes = stream.read(8 * 1024 + 1)
            if len(manifest_bytes) > 8 * 1024:
                raise DeploymentControlError("manifest exceeds the multicast control-plane size limit")
            manifest = ImageManifest.from_json(manifest_bytes.decode("utf-8"))
            if manifest.image_id != job.image_id:
                raise DeploymentControlError("manifest image identifier does not match the multicast job")
            if manifest.image_type != job.target_type:
                raise DeploymentControlError("manifest image type does not match the multicast job target type")
            if not manifest.artifacts:
                raise DeploymentControlError("multicast image manifest contains no artifacts")
            for artifact in manifest.artifacts:
                verify_artifact_file(os.path.join(repository, artifact.filename), artifact)
        except (OSError, UnicodeError, ManifestValidationError, UDPcastError) as exc:
            raise DeploymentControlError(f"cannot verify multicast image manifest: {exc}") from exc
        verified_clients = self._verify_multicast_receivers(
            udpcast_config, allow_fallback=job.transport == "auto",
        )
        if job.transport == "auto" and len(verified_clients) != len(clients):
            return self.run_unicast_restore_job(
                repository, manifest_path, result_timeout=result_timeout,
                negotiated_transport="unicast",
            )
        with self._lock:
            self._sessions = {mac: sock for mac, sock in self._sessions.items() if mac in verified_clients}
        started = self.arm_and_start(
            transport="multicast" if job.transport == "auto" else None,
        )
        # A failed START is isolated to that Client. Peers that accepted START
        # continue with the identical manifest and multicast payload.
        offer = {
            "type": "transfer_offer",
            "job_id": job.job_id,
            "image_id": job.image_id,
            "manifest_b64": base64.b64encode(manifest_bytes).decode("ascii"),
        }
        with self._lock:
            sessions = tuple(
                (mac, self._sessions.get(mac))
                for mac in sorted(started)
            )
        active_sessions: list[tuple[str, Any]] = []
        for mac, connection in sessions:
            try:
                if connection is None:
                    raise DeploymentControlError("control session is unavailable")
                send_control_message(connection, offer)
                active_sessions.append((mac, connection))
            except (OSError, DeploymentControlError) as exc:
                self._record_transfer_failure(
                    mac, f"multicast restore offer failed: {exc}",
                )
        if not active_sessions:
            raise DeploymentControlError(
                "no Client accepted the multicast restore offer; no data was sent"
            )

        # UDPcast must not require every receiver: a single broken receiver
        # must not hold up the other Clients that joined the same multicast.
        resilient_config = replace(udpcast_config, min_receivers=1)
        try:
            for artifact in manifest.artifacts:
                source_path = os.path.join(repository, artifact.filename)
                send_multicast_artifact(
                    self.coordinator, source_path, manifest_path,
                    resilient_config, firewall=self.firewall,
                )
        except (OSError, DeploymentControlError, UDPcastError, PXEFirewallError) as exc:
            # These are sender/repository-wide failures, not receiver-local
            # failures, so every active receiver necessarily shares the error.
            for mac, _connection in active_sessions:
                self._record_transfer_failure(mac, f"multicast restore failed: {exc}")
            raise DeploymentControlError(f"multicast restore transfer failed: {exc}") from exc
        return self.collect_results(timeout=result_timeout)

    def collect_results(self, *, timeout: float = 86400) -> dict[str, str]:
        """Collect each Client result independently, without serial socket waits."""
        from concurrent.futures import ThreadPoolExecutor, as_completed

        with self._lock:
            sessions = tuple(self._sessions.items())

        def collect_one(mac: str, connection: Any) -> tuple[str, str]:
            record = next(
                (item for item in self.coordinator.clients() if item.mac_address == mac), None,
            )
            if record is not None and record.state in {
                ClientState.SUCCEEDED, ClientState.FAILED, ClientState.DISCONNECTED,
            }:
                try:
                    connection.close()
                except OSError:
                    # A terminal coordinator state is authoritative; a stale
                    # socket close must not abort collection for other Clients.
                    pass
                return mac, record.state.value
            try:
                connection.settimeout(timeout)
                message = receive_control_message(connection)
                while message.get("type") == "progress":
                    self._record_client_progress(mac, message)
                    message = receive_control_message(connection)
                if message.get("type") != "result":
                    raise DeploymentControlError("client did not send a terminal result")
                if set(message) != {"type", "job_id", "success", "detail"}:
                    raise DeploymentControlError("client result contains missing or unknown fields")
                if message["job_id"] != self.coordinator.job.job_id:
                    raise DeploymentControlError("client result belongs to another job")
                if not isinstance(message["success"], bool):
                    raise DeploymentControlError("client result success flag must be boolean")
                detail = message["detail"]
                if not isinstance(detail, str) or len(detail) > 512:
                    raise DeploymentControlError("client result detail is invalid")
                self.coordinator.report_result(mac, success=message["success"], detail=detail)
                return mac, "succeeded" if message["success"] else "failed"
            except (OSError, DeploymentControlError, CoordinatorError, TimeoutError) as exc:
                try:
                    self.coordinator.disconnect_client(mac, f"result not received: {exc}")
                except CoordinatorError:
                    # A concurrent transfer worker may already have committed
                    # a terminal result. Never let a later socket error replace
                    # that authoritative coordinator state in the returned map.
                    pass
                record = next(
                    (item for item in self.coordinator.clients() if item.mac_address == mac),
                    None,
                )
                if record is not None and record.state in {
                    ClientState.SUCCEEDED, ClientState.FAILED, ClientState.DISCONNECTED,
                }:
                    return mac, record.state.value
                return mac, "disconnected"
            finally:
                try:
                    connection.close()
                except OSError:
                    # Socket cleanup is best-effort and must not discard this
                    # Client's result or prevent collection from its peers.
                    pass

        results: dict[str, str] = {}
        if not sessions:
            return results
        with ThreadPoolExecutor(max_workers=len(sessions), thread_name_prefix="feclora-results") as pool:
            futures = [pool.submit(collect_one, mac, connection) for mac, connection in sessions]
            for future in as_completed(futures):
                mac, result = future.result()
                results[mac] = result
        return results

    def cancel(self) -> None:
        # Persist the terminal transition before telling peers to stop.
        self.coordinator.cancel()
        with self._lock:
            sessions = tuple(self._sessions.items())
            self._sessions.clear()
            getattr(self, "_client_multicast_capability", {}).clear()
            self._target_devices.clear()
        for mac, connection in sessions:
            try:
                send_control_message(connection, {
                    "type": "cancel", "job_id": self.coordinator.job.job_id,
                })
            except (OSError, DeploymentControlError):
                pass
            try:
                self.coordinator.disconnect_client(
                    mac, "Deployment job cancelled before arming",
                )
            except CoordinatorError:
                # Cancellation is already durable; a stale/terminal session
                # must not prevent notification and closure of peer sessions.
                pass
            try:
                connection.close()
            except OSError:
                # One stale peer must not prevent cancellation cleanup for others.
                pass



def inspect_deployment_job(
    host: str,
    port: int,
    *,
    mac_address: str,
    job_id: str,
    timeout: float = 15,
    source_address: str | None = None,
    network_interface: str | None = None,
) -> DeploymentJob:
    """Read a job offer over the plain TCP deployment control channel."""
    if not isinstance(mac_address, str) or not mac_address or len(mac_address) > 32:
        raise DeploymentControlError("client MAC address is required")
    if not isinstance(job_id, str) or not job_id or len(job_id) > 64:
        raise DeploymentControlError("deployment job UUID is required")
    connection = connect_tcp(
        host, port, timeout=timeout, io_timeout=timeout,
        source_address=source_address, network_interface=network_interface,
    )
    with connection:
        send_control_message(connection, {
            "type": "inspect", "job_id": job_id, "mac_address": mac_address.lower(),
        })
        offer = receive_control_message(connection, expected_type="job")
        if set(offer) != {"type", "job"}:
            raise DeploymentControlError("server job offer contains missing or unknown fields")
        try:
            job = DeploymentJob.from_dict(offer["job"])
        except (JobValidationError, TypeError) as exc:
            raise DeploymentControlError(f"server supplied an invalid deployment job: {exc}") from exc
        if job.job_id != job_id or not job.authorizes_client(mac_address):
            raise DeploymentControlError("job does not authorize this Client MAC")
        return job


def join_deployment(
    host: str,
    port: int,
    *,
    mac_address: str,
    job_id: str,
    prepare_local_target: Callable[[DeploymentJob], LocalTargetApproval],
    execute_job: Callable[[DeploymentJob, Any, LocalTargetApproval], tuple[bool, str]],
    timeout: float = 120,
    source_address: str | None = None,
    network_interface: str | None = None,
    multicast_receive_interface: str | None = None,
    multicast_firewall: Any = None,
    image_encrypt: bool = False,
) -> tuple[DeploymentJob, bool, str]:
    """Connect over plain TCP, obtain local target approval, then execute on START."""
    if not isinstance(mac_address, str) or not mac_address or len(mac_address) > 32:
        raise DeploymentControlError("client MAC address is required")
    if not isinstance(job_id, str) or not job_id or len(job_id) > 64:
        raise DeploymentControlError("deployment job UUID is required")
    if not isinstance(image_encrypt, bool):
        raise DeploymentControlError("image_encrypt must be a boolean")
    connection = connect_tcp(
        host, port, timeout=15, io_timeout=timeout,
        source_address=source_address, network_interface=network_interface,
    )
    with connection:
        send_control_message(connection, {
            "type": "hello", "job_id": job_id, "mac_address": mac_address.lower(),
            "image_encrypt": image_encrypt,
        })
        offer = receive_control_message(connection, expected_type="job")
        if set(offer) != {"type", "job"}:
            raise DeploymentControlError("server job offer contains missing or unknown fields")
        try:
            job = DeploymentJob.from_dict(offer["job"])
        except (JobValidationError, TypeError) as exc:
            raise DeploymentControlError(f"server supplied an invalid deployment job: {exc}") from exc
        if job.job_id != job_id or not job.authorizes_client(mac_address):
            raise DeploymentControlError("job does not authorize this Client MAC")
        approval = prepare_local_target(job)
        if callable(multicast_receive_interface):
            multicast_receive_interface = multicast_receive_interface()
        if not isinstance(approval, LocalTargetApproval):
            raise DeploymentControlError("local target callback must return a LocalTargetApproval")
        device_path = approval.device_path
        if (not isinstance(device_path, str) or not device_path.startswith("/dev/")
                or len(device_path) > 256 or posixpath.normpath(device_path) != device_path
                or "//" in device_path or any(ord(c) < 32 for c in device_path)):
            raise DeploymentControlError("local target approval contains an invalid device path")
        description = approval.description
        if (not isinstance(description, str) or not description
                or len(description) > 256 or "/dev/" in description
                or any(ord(c) < 32 for c in description)):
            raise DeploymentControlError("local target approval contains an invalid description")
        required_confirmation = (
            f"ERASE {device_path}"
            if job.operation in {"restore", "clone"}
            else f"READ {device_path}"
        )
        if approval.confirmation != required_confirmation:
            raise DeploymentControlError("local typed target confirmation does not match the selected device")
        ready_message = {
            "type": "ready", "job_id": job.job_id,
            "target_description": description, "locally_authorized": True,
            "multicast_capable": bool(multicast_receive_interface),
        }
        if job.operation == "clone":
            ready_message["target_device"] = device_path
        send_control_message(connection, ready_message)
        while True:
            start = receive_control_message(connection)
            if start.get("type") != "multicast_probe":
                break
            expected_probe = {"type", "job_id", "group", "port", "nonce"}
            if (job.transport not in {"multicast", "auto"} or set(start) != expected_probe
                    or start.get("job_id") != job.job_id
                    or start.get("group") != job.multicast_group
                    or isinstance(start.get("port"), bool)
                    or not isinstance(start.get("port"), int)
                    or not 1024 <= start["port"] <= 65535
                    or not isinstance(start.get("nonce"), str)
                    or len(start["nonce"]) != 48):
                raise DeploymentControlError("Server multicast probe is invalid or this Client has no selected multicast interface")
            probe_socket = None
            listening_sent = False
            received = False
            try:
                if not multicast_receive_interface:
                    raise DeploymentControlError("selected Client multicast interface is no longer available")
                addresses = discover_interface_addresses(multicast_receive_interface)
                local_address = next((item.address for item in addresses
                                      if ipaddress.ip_address(item.address).version == 4), None)
                if not local_address:
                    raise DeploymentControlError("selected Client multicast interface has no IPv4 address")
                if multicast_firewall is None:
                    raise DeploymentControlError("Client multicast probe requires a scoped firewall manager")
                with multicast_firewall_scope(
                    multicast_firewall, multicast_receive_interface, job.multicast_port,
                    extra_udp_ports=(start["port"],),
                ):
                    probe_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                    probe_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe_socket.bind(("", start["port"]))
                    membership = socket.inet_aton(start["group"]) + socket.inet_aton(local_address)
                    probe_socket.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
                    send_control_message(connection, {
                        "type": "multicast_listening", "job_id": job.job_id,
                        "nonce": start["nonce"], "ready": True,
                    })
                    listening_sent = True
                    probe_socket.settimeout(min(10, max(2, timeout)))
                    datagram, _sender = probe_socket.recvfrom(256)
                    received = datagram == start["nonce"].encode("ascii")
            except Exception as exc:
                if job.transport != "auto":
                    raise DeploymentControlError(f"multicast receive probe failed: {exc}") from exc
            finally:
                if probe_socket is not None:
                    probe_socket.close()
            if not listening_sent:
                send_control_message(connection, {
                    "type": "multicast_listening", "job_id": job.job_id,
                    "nonce": start["nonce"], "ready": False,
                })
            send_control_message(connection, {
                "type": "multicast_received", "job_id": job.job_id,
                "nonce": start["nonce"], "received": received,
            })
            if not received and job.transport != "auto":
                raise DeploymentControlError("multicast receive probe did not receive the Server datagram")
        operation_passphrase: bytearray | None = None
        if start.get("type") == "age_passphrase":
            expected_phrase_fields = {"type", "job_id", "passphrase"}
            phrase = start.get("passphrase")
            if (job.operation not in {"save", "restore"}
                    or set(start) != expected_phrase_fields
                    or start.get("job_id") != job.job_id
                    or not isinstance(phrase, str) or not phrase
                    or len(phrase.encode("utf-8")) > 1024
                    or any(char in phrase for char in "\r\n\x00")):
                raise DeploymentControlError("Server age passphrase delivery is invalid or belongs to another job")
            operation_passphrase = bytearray(phrase.encode("utf-8"))
            send_control_message(connection, {
                "type": "age_passphrase_received", "job_id": job.job_id,
            })
            try:
                start = receive_control_message(connection)
            except Exception:
                operation_passphrase[:] = b"\x00" * len(operation_passphrase)
                raise
        if (getattr(execute_job, "requires_age_passphrase", False)
                and job.operation in {"save", "restore"}
                and operation_passphrase is None):
            raise DeploymentControlError(
                "Server did not deliver the mandatory coordinator age passphrase before START"
            )
        if start.get("type") == "cancel":
            if set(start) != {"type", "job_id"} or start.get("job_id") != job.job_id:
                raise DeploymentControlError("server cancellation is not bound to this job")
            if operation_passphrase is not None:
                operation_passphrase[:] = b"\x00" * len(operation_passphrase)
            raise DeploymentControlError("server cancelled the deployment before start")
        expected_start_fields = {"type", "job_id", "operation", "image_id"}
        if job.transport == "auto":
            expected_start_fields.add("transport")
        if set(start) != expected_start_fields:
            raise DeploymentControlError("server start command contains missing or unknown fields")
        if start.get("type") != "start" or start.get("job_id") != job.job_id:
            raise DeploymentControlError("server did not arm this deployment job")
        if start.get("operation") != job.operation or start.get("image_id") != job.image_id:
            raise DeploymentControlError("server start command does not match the active job")
        effective_job = job
        if job.transport == "auto":
            selected_transport = start.get("transport")
            if selected_transport not in {"unicast", "multicast"}:
                raise DeploymentControlError("Server did not select a supported transport before START")
            effective_job = replace(job, transport=selected_transport)
        elif "transport" in start:
            raise DeploymentControlError("Server must not override a statically selected transport")
        try:
            if operation_passphrase is not None:
                passphrase_callback = getattr(execute_job, "set_age_passphrase", None)
                if not callable(passphrase_callback):
                    raise DeploymentControlError(
                        "Client runtime does not accept the required operation age passphrase"
                    )
                passphrase_callback(operation_passphrase)
            success, detail = execute_job(effective_job, connection, approval)
        except Exception as exc:
            success, detail = False, str(exc)
        finally:
            if operation_passphrase is not None:
                operation_passphrase[:] = b"\x00" * len(operation_passphrase)
        if not isinstance(success, bool) or not isinstance(detail, str):
            raise DeploymentControlError("Client execution callback returned an invalid result")
        detail = detail[:512]
        send_control_message(connection, {
            "type": "result", "job_id": job.job_id,
            "success": success, "detail": detail,
        })
        return effective_job, success, detail
