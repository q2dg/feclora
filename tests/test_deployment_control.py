import hashlib
import io
import json
import os
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from feclora.deployment.control import (
    DeploymentControlError,
    DeploymentControlServer,
    LocalTargetApproval,
    inspect_deployment_job,
    join_deployment,
    receive_control_message,
    send_control_message,
)
from feclora.deployment.coordinator import DeploymentCoordinator, JobState
from feclora.deployment.job import DeploymentJob
from feclora.network.udpcast import UDPcastConfig
from feclora.deployment.coordinator import ClientState


JOB_ID = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
MAC = "52:54:00:12:34:56"


def make_job(**changes):
    payload = {
        "schema_version": 2, "job_id": JOB_ID, "operation": "restore",
        "image_id": "golden-image", "authorized_clients": [MAC],
        "network_interface": "enp1s0", "transport": "unicast",
        "start_policy": "manual", "expected_clients": None, "start_deadline": None,
    }
    payload.update(changes)
    return DeploymentJob.from_dict(payload)


def frame(message):
    encoded = json.dumps(message, separators=(",", ":")).encode("ascii")
    return struct.pack("!I", len(encoded)) + encoded


class FakeSocket:
    def __init__(self, incoming=b""):
        self.incoming = bytearray(incoming)
        self.outgoing = bytearray()
        self.timeout = None
        self.closed = False

    def recv(self, count):
        result = bytes(self.incoming[:count])
        del self.incoming[:count]
        return result

    def sendall(self, data):
        self.outgoing.extend(data)

    def settimeout(self, value):
        self.timeout = value

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


class ListenerShutdownRaceTests(unittest.TestCase):
    def test_ready_client_is_not_registered_after_shutdown_begins(self):
        accepted = FakeSocket()
        job = SimpleNamespace(job_id=JOB_ID, operation="restore", authorizes_client=lambda mac: mac == MAC, to_dict=lambda: {})
        coordinator = Mock()
        coordinator.job = job

        def mark_ready(_mac):
            server._stop_event.set()

        coordinator.mark_ready.side_effect = mark_ready
        server = object.__new__(DeploymentControlServer)
        server._lock = threading.RLock()
        server._pending_sockets = set()
        server._stop_event = threading.Event()
        server._sessions = {}
        server._target_devices = {}
        server._client_image_encryption = {}
        server.coordinator = coordinator
        listener = SimpleNamespace(accept=lambda: (accepted, ("192.0.2.20", 40000)))
        messages = [
            {"type": "hello", "job_id": JOB_ID, "mac_address": MAC, "image_encrypt": False},
            {"type": "ready", "job_id": JOB_ID, "target_description": "approved target",
             "locally_authorized": True, "multicast_capable": False},
        ]
        with patch("feclora.deployment.control.receive_control_message", side_effect=messages), \
             patch("feclora.deployment.control.send_control_message"):
            with self.assertRaisesRegex(DeploymentControlError, "stopped during Client admission"):
                server.accept_ready_client(listener)
        self.assertTrue(accepted.closed)
        self.assertEqual(server._sessions, {})
        self.assertEqual(server._pending_sockets, set())
        coordinator.disconnect_client.assert_called_once()

    def test_plain_tcp_socket_created_during_shutdown_is_not_readded_as_pending(self):
        accepted = FakeSocket()
        connection = FakeSocket()
        server = object.__new__(DeploymentControlServer)
        server._lock = threading.RLock()
        server._pending_sockets = set()
        server._stop_event = threading.Event()
        server._pending_sockets.add(accepted)
        listener = SimpleNamespace(accept=lambda: (accepted, ("192.0.2.20", 40000)))
        with patch("feclora.deployment.control.accept_tcp", side_effect=lambda sock, **_kwargs: (
            server._stop_event.set() or connection
        )):
            self.assertIsNone(server.accept_ready_client(listener))
        self.assertTrue(connection.closed)
        self.assertNotIn(accepted, server._pending_sockets)
        self.assertNotIn(connection, server._pending_sockets)

    def test_socket_accepted_after_shutdown_begins_is_closed_immediately(self):
        fake = FakeSocket()
        server = object.__new__(DeploymentControlServer)
        server._lock = threading.RLock()
        server._pending_sockets = set()
        server._stop_event = threading.Event()
        server._stop_event.set()
        listener = SimpleNamespace(accept=lambda: (fake, ("192.0.2.20", 40000)))
        self.assertIsNone(server.accept_ready_client(listener))
        self.assertTrue(fake.closed)
        self.assertEqual(server._pending_sockets, set())


class ListenerErrorTests(unittest.TestCase):
    def test_stop_retains_listener_thread_when_join_times_out_and_can_retry(self):
        class SlowThread:
            def __init__(self):
                self.alive = True
                self.join_timeouts = []

            def join(self, timeout):
                self.join_timeouts.append(timeout)

            def is_alive(self):
                return self.alive

        server = DeploymentControlServer(
            DeploymentCoordinator(make_job()),
        )
        listener_thread = SlowThread()
        server._listener_thread = listener_thread

        with self.assertRaisesRegex(DeploymentControlError, "did not stop within 3 seconds"):
            server.stop()

        self.assertIs(server._listener_thread, listener_thread)
        self.assertEqual(listener_thread.join_timeouts, [3])
        self.assertTrue(any("did not stop" in item for item in server.listener_errors))

        listener_thread.alive = False
        server.stop()
        self.assertIsNone(server._listener_thread)
        self.assertEqual(listener_thread.join_timeouts, [3, 3])

    def test_listener_error_history_is_bounded_and_truncated(self):
        server = object.__new__(DeploymentControlServer)
        server._lock = threading.RLock()
        server.listener_errors = []
        for index in range(100):
            server._record_listener_error(f"listener error {index}")
        self.assertEqual(len(server.listener_errors), 64)
        self.assertEqual(server.listener_errors[0], "listener error 36")
        self.assertEqual(server.listener_errors[-1], "listener error 99")
        server._record_listener_error("x" * 600)
        self.assertEqual(len(server.listener_errors[-1]), 512)


class ClientProgressTests(unittest.TestCase):
    def test_physical_clone_progress_is_accepted_for_running_receiver(self):
        from types import SimpleNamespace

        server = object.__new__(DeploymentControlServer)
        server.coordinator = SimpleNamespace(
            job=SimpleNamespace(job_id=JOB_ID, operation="clone"),
            clients=lambda: (SimpleNamespace(
                mac_address=MAC, state=ClientState.RUNNING,
            ),),
        )
        server._lock = threading.RLock()
        server._progress = {}
        message = {
            "type": "progress", "job_id": JOB_ID, "phase": "clone",
            "completed_bytes": 4096, "total_bytes": 8192,
        }
        with patch("feclora.deployment.control.time.monotonic", return_value=10.0):
            server._record_client_progress(MAC, message)
        progress = server.client_progress()[MAC]
        self.assertEqual(progress["phase"], "clone")
        self.assertEqual(progress["completed_bytes"], 4096)
        self.assertEqual(progress["total_bytes"], 8192)

    def test_progress_frame_is_validated_and_exposed_with_throughput(self):
        server = object.__new__(DeploymentControlServer)
        server.coordinator = DeploymentCoordinator(make_job())
        server.coordinator.register_client(MAC)
        server.coordinator.mark_ready(MAC)
        server.coordinator.arm()
        server.coordinator.mark_running(MAC)
        server._lock = threading.RLock()
        server._progress = {}
        first = {
            "type": "progress", "job_id": JOB_ID, "phase": "restore",
            "completed_bytes": 1024, "total_bytes": 4096,
        }
        with patch("feclora.deployment.control.time.monotonic", side_effect=[10.0, 12.0]):
            server._record_client_progress(MAC, first)
            server._record_client_progress(MAC, {**first, "completed_bytes": 2048})
        progress = server.client_progress()[MAC]
        self.assertEqual(progress["completed_bytes"], 2048)
        self.assertEqual(progress["total_bytes"], 4096)
        self.assertEqual(progress["bytes_per_second"], 512.0)
        self.assertNotIn("monotonic", progress)

    def test_progress_persists_initial_and_bounded_byte_checkpoints(self):
        server = object.__new__(DeploymentControlServer)
        server.coordinator = DeploymentCoordinator(make_job())
        server.coordinator.register_client(MAC)
        server.coordinator.mark_ready(MAC)
        server.coordinator.arm()
        server.coordinator.mark_running(MAC)
        server._lock = threading.RLock()
        server._progress = {}
        server._last_persisted_progress = {}
        server._progress_event_sink = Mock()
        frame = {
            "type": "progress", "job_id": JOB_ID, "phase": "restore",
            "completed_bytes": 1024, "total_bytes": 4 * 1024 * 1024,
        }
        with patch("feclora.deployment.control.time.monotonic", side_effect=[10.0, 11.0, 12.0]):
            server._record_client_progress(MAC, frame)
            server._record_client_progress(MAC, {**frame, "completed_bytes": 2048})
            server._record_client_progress(MAC, {**frame, "completed_bytes": 1024 * 1024 + 1024})
        self.assertEqual(server._progress_event_sink.call_count, 2)
        saved = server._progress_event_sink.call_args_list[-1].args[0]
        self.assertEqual(saved["event"], "client_progress")
        self.assertEqual(saved["client_mac"], MAC)
        self.assertEqual(saved["progress"]["completed_bytes"], 1024 * 1024 + 1024)

    def test_progress_is_not_published_in_memory_when_journal_write_fails(self):
        server = object.__new__(DeploymentControlServer)
        server.coordinator = DeploymentCoordinator(make_job())
        server.coordinator.register_client(MAC)
        server.coordinator.mark_ready(MAC)
        server.coordinator.arm()
        server.coordinator.mark_running(MAC)
        server._lock = threading.RLock()
        server._progress = {}
        server._last_persisted_progress = {}
        server._progress_event_sink = Mock(side_effect=OSError("disk full"))
        frame = {
            "type": "progress", "job_id": JOB_ID, "phase": "restore",
            "completed_bytes": 1024, "total_bytes": 4096,
        }
        with self.assertRaisesRegex(DeploymentControlError, "could not persist"):
            server._record_client_progress(MAC, frame)
        self.assertEqual(server.client_progress(), {})
        self.assertEqual(server._last_persisted_progress, {})

    def test_progress_is_rejected_after_client_reaches_terminal_state(self):
        server = object.__new__(DeploymentControlServer)
        coordinator = DeploymentCoordinator(make_job())
        coordinator.register_client(MAC)
        coordinator.mark_ready(MAC)
        coordinator.arm()
        coordinator.mark_running(MAC)
        coordinator.report_result(MAC, success=True)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        server._progress = {}
        frame = {
            "type": "progress", "job_id": JOB_ID, "phase": "restore",
            "completed_bytes": 4096, "total_bytes": 4096,
        }
        with self.assertRaisesRegex(DeploymentControlError, "running Client session"):
            server._record_client_progress(MAC, frame)
        self.assertEqual(server.client_progress(), {})

    def test_progress_counter_cannot_move_backwards_within_phase(self):
        server = object.__new__(DeploymentControlServer)
        server.coordinator = DeploymentCoordinator(make_job())
        server.coordinator.register_client(MAC)
        server.coordinator.mark_ready(MAC)
        server.coordinator.arm()
        server.coordinator.mark_running(MAC)
        server._lock = threading.RLock()
        server._progress = {}
        frame = {
            "type": "progress", "job_id": JOB_ID, "phase": "restore",
            "completed_bytes": 2048, "total_bytes": 4096,
        }
        with patch("feclora.deployment.control.time.monotonic", side_effect=[10.0, 11.0]):
            server._record_client_progress(MAC, frame)
            with self.assertRaisesRegex(DeploymentControlError, "moved backwards"):
                server._record_client_progress(MAC, {**frame, "completed_bytes": 1024})
        self.assertEqual(server.client_progress()[MAC]["completed_bytes"], 2048)

    def test_transfer_progress_is_a_distinct_phase_with_independent_throughput(self):
        server = object.__new__(DeploymentControlServer)
        server.coordinator = DeploymentCoordinator(make_job())
        server.coordinator.register_client(MAC)
        server.coordinator.mark_ready(MAC)
        server.coordinator.arm()
        server.coordinator.mark_running(MAC)
        server._lock = threading.RLock()
        server._progress = {}
        restore = {
            "type": "progress", "job_id": JOB_ID, "phase": "restore",
            "completed_bytes": 5000, "total_bytes": 10000,
        }
        transfer = {**restore, "phase": "transfer", "completed_bytes": 100, "total_bytes": 1000}
        with patch("feclora.deployment.control.time.monotonic", side_effect=[10.0, 11.0, 13.0]):
            server._record_client_progress(MAC, restore)
            server._record_client_progress(MAC, transfer)
            server._record_client_progress(MAC, {**transfer, "completed_bytes": 200})
        progress = server.client_progress()[MAC]
        self.assertEqual(progress["phase"], "transfer")
        self.assertEqual(progress["completed_bytes"], 200)
        self.assertEqual(progress["bytes_per_second"], 50.0)

    def test_progress_rejects_wrong_job_and_invalid_counters(self):
        server = object.__new__(DeploymentControlServer)
        server.coordinator = DeploymentCoordinator(make_job())
        server.coordinator.register_client(MAC)
        server.coordinator.mark_ready(MAC)
        server.coordinator.arm()
        server.coordinator.mark_running(MAC)
        server._lock = threading.RLock()
        server._progress = {}
        valid = {
            "type": "progress", "job_id": JOB_ID, "phase": "restore",
            "completed_bytes": 1024, "total_bytes": 4096,
        }
        with self.assertRaisesRegex(DeploymentControlError, "another deployment job"):
            server._record_client_progress(MAC, {**valid, "job_id": "00000000-0000-4000-8000-000000000000"})
        with self.assertRaisesRegex(DeploymentControlError, "byte counters"):
            server._record_client_progress(MAC, {**valid, "completed_bytes": True})


class OperationPassphraseRequirementTests(unittest.TestCase):
    def test_save_requires_passphrase_only_when_client_selected_encryption(self):
        coordinator = DeploymentCoordinator(make_job(operation="save"))
        server = DeploymentControlServer(
            coordinator,
require_operation_passphrase=True,
        )
        server._sessions = {MAC: FakeSocket()}
        server._client_image_encryption[MAC] = False
        self.assertFalse(server.operation_passphrase_required())
        server._client_image_encryption[MAC] = True
        self.assertTrue(server.operation_passphrase_required())

    def test_restore_requirement_is_derived_from_validated_server_image_state(self):
        coordinator = DeploymentCoordinator(make_job(operation="restore"))
        server = DeploymentControlServer(
            coordinator,
require_operation_passphrase=False,
        )
        self.assertFalse(server.operation_passphrase_required())
        server.require_operation_passphrase = True
        self.assertTrue(server.operation_passphrase_required())


class TransferFailureTests(unittest.TestCase):
    def test_restore_transfer_timeout_is_reported_failed_and_closes_session(self):
        coordinator = DeploymentCoordinator(make_job())
        coordinator.register_client(MAC)
        coordinator.mark_ready(MAC)
        connection = FakeSocket()
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        server._sessions = {MAC: connection}
        server._progress = {}
        server._last_persisted_progress = {}
        server._progress_event_sink = None

        with patch("feclora.deployment.control.send_control_message"), \
             patch("feclora.deployment.control.send_image_set", side_effect=TimeoutError("transfer timed out")):
            self.assertEqual(server.arm_and_start(), (MAC,))
            with self.assertRaisesRegex(DeploymentControlError, "restore image transfer failed: transfer timed out"):
                server.send_restore_image(
                    MAC, "/repository", "/repository/golden-image.manifest.json",
                )

        self.assertEqual(connection.timeout, 300)
        self.assertTrue(connection.closed)
        self.assertEqual(server.collect_results(), {MAC: "failed"})
        self.assertEqual(coordinator.state, JobState.FAILED)


    def test_save_transfer_timeout_is_reported_failed_and_closes_session(self):
        coordinator = DeploymentCoordinator(make_job(operation="save"))
        coordinator.register_client(MAC)
        coordinator.mark_ready(MAC)
        connection = FakeSocket()
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        server._sessions = {MAC: connection}
        server._progress = {}
        server._last_persisted_progress = {}
        server._progress_event_sink = None

        with patch("feclora.deployment.control.send_control_message"), \
             patch("feclora.deployment.control.receive_control_message", side_effect=TimeoutError("transfer timed out")):
            self.assertEqual(server.arm_and_start(), (MAC,))
            with self.assertRaisesRegex(DeploymentControlError, "saved image transfer failed: transfer timed out"):
                server.receive_saved_image(
                    MAC, "/repository",
                )

        self.assertTrue(connection.closed)
        self.assertEqual(server.collect_results(), {MAC: "failed"})
        self.assertEqual(coordinator.state, JobState.FAILED)



class ControlListenerLifecycleTests(unittest.TestCase):
    def test_listener_thread_start_failure_closes_listener_and_resets_state(self):
        class Listener:
            def __init__(self):
                self.closed = False

            def setsockopt(self, *args):
                pass

            def bind(self, address):
                pass

            def listen(self, backlog):
                pass

            def settimeout(self, timeout):
                pass

            def getsockname(self):
                return ("127.0.0.1", 9443)

            def close(self):
                self.closed = True

        listener = Listener()
        server = DeploymentControlServer(
            DeploymentCoordinator(make_job()),
        )
        with (
            patch("feclora.deployment.control.socket.socket", return_value=listener),
            patch("feclora.deployment.control.threading.Thread.start",
                  side_effect=RuntimeError("thread creation failed")),
        ):
            with self.assertRaisesRegex(
                DeploymentControlError, "cannot start deployment control listener: thread creation failed",
            ):
                server.start("127.0.0.1", 0)

        self.assertTrue(listener.closed)
        self.assertIsNone(server._listener)
        self.assertIsNone(server._listener_thread)


    def test_firewall_cleanup_failure_preserves_recovery_state_and_callback(self):
        class Firewall:
            def is_open(self, interface):
                return False

            def open(self, interface, ports, include_tftp=False):
                pass

            def export_state(self, interface):
                return {"zone": "feclora-pxe-12345678", "restore_zone": "public",
                        "ports": ["9443/tcp"]}

            def close(self, interface):
                raise RuntimeError("firewalld unavailable")

        firewall = Firewall()
        callbacks = []
        server = DeploymentControlServer(
            DeploymentCoordinator(make_job()),
            firewall=firewall, interface="enp1s0",
        )
        server.start("127.0.0.1", 0, firewall_state_callback=callbacks.append)
        self.assertTrue(callbacks[0]["opened_by_service"])
        with self.assertRaisesRegex(DeploymentControlError, "firewall cleanup failed"):
            server.stop()
        self.assertEqual(len(callbacks), 1)
        self.assertIsNotNone(server._firewall_state_callback)
        self.assertTrue(server._firewall_opened)

    def test_stop_retains_firewall_callback_when_persisted_state_clear_fails(self):
        class Firewall:
            def is_open(self, interface):
                return False

            def open(self, interface, ports, include_tftp=False):
                pass

            def export_state(self, interface):
                return {"zone": "feclora-pxe-12345678", "restore_zone": "public",
                        "ports": ["9443/tcp"]}

            def close(self, interface):
                pass

        attempts = []
        def state_callback(value):
            attempts.append(value)
            if value is None and attempts.count(None) == 1:
                raise RuntimeError("journal temporarily unavailable")

        server = DeploymentControlServer(
            DeploymentCoordinator(make_job()),
            firewall=Firewall(), interface="enp1s0",
        )
        server._firewall_state_callback = state_callback
        server._firewall_opened = True

        with self.assertRaisesRegex(DeploymentControlError, "could not clear persisted"):
            server.stop()

        self.assertTrue(server._firewall_opened is False)
        self.assertIs(server._firewall_state_callback, state_callback)
        server.stop()
        self.assertEqual(attempts.count(None), 2)
        self.assertIsNone(server._firewall_state_callback)


    def test_stop_attempts_zone_cleanup_after_port_removal_failure(self):
        class Firewall:
            def __init__(self):
                self.close_attempted = False

            def remove_ports(self, interface, ports):
                raise RuntimeError("port removal failed")

            def close(self, interface):
                self.close_attempted = True

        server = DeploymentControlServer(
            DeploymentCoordinator(make_job()),
            firewall=Firewall(), interface="enp1s0",
        )
        callback_values = []
        server._firewall_added = ("9443/tcp",)
        server._firewall_opened = True
        server._firewall_state_callback = callback_values.append

        with self.assertRaisesRegex(DeploymentControlError, "firewall cleanup failed"):
            server.stop()

        self.assertTrue(server.firewall.close_attempted)
        self.assertEqual(server._firewall_added, ("9443/tcp",))
        self.assertFalse(server._firewall_opened)
        self.assertEqual(callback_values, [])
        self.assertTrue(any("port cleanup failed" in item for item in server.listener_errors))


    def test_listener_startup_rollback_attempts_all_cleanup_and_preserves_original_error(self):
        class Firewall:
            def __init__(self):
                self.removal_attempted = False

            def is_open(self, interface):
                return True

            def add_ports(self, interface, ports):
                return tuple(ports)

            def export_state(self, interface):
                return {"zone": "feclora-pxe-12345678", "restore_zone": "public",
                        "ports": ["9443/tcp"]}

            def remove_ports(self, interface, ports):
                self.removal_attempted = True
                raise RuntimeError("firewalld port rollback failed")

        class Listener:
            def __init__(self):
                self.closed = False

            def setsockopt(self, *args):
                pass

            def bind(self, address):
                pass

            def listen(self, backlog):
                pass

            def settimeout(self, timeout):
                pass

            def getsockname(self):
                return ("127.0.0.1", 9443)

            def close(self):
                self.closed = True

        listener = Listener()
        firewall = Firewall()
        callback_values = []

        def state_callback(value):
            callback_values.append(value)
            if value is not None:
                raise RuntimeError("state persistence failed")

        server = DeploymentControlServer(
            DeploymentCoordinator(make_job()),
            firewall=firewall, interface="enp1s0",
        )
        with patch("feclora.deployment.control.socket.socket", return_value=listener):
            with self.assertRaisesRegex(
                DeploymentControlError, "cannot bind deployment control listener: state persistence failed",
            ):
                server.start("127.0.0.1", 0, firewall_state_callback=state_callback)

        self.assertTrue(listener.closed)
        self.assertTrue(firewall.removal_attempted)
        self.assertEqual(server._firewall_added, ("9443/tcp",))
        self.assertIs(server._firewall_state_callback, state_callback)
        self.assertEqual(len(callback_values), 1)
        self.assertIsNotNone(callback_values[0])
        self.assertTrue(any("firewall port rollback failed" in item for item in server.listener_errors))


    def test_listener_persists_and_clears_firewall_ownership_callback(self):
        class Firewall:
            def __init__(self):
                self.opened = False

            def is_open(self, interface):
                return self.opened

            def open(self, interface, ports, include_tftp=False):
                self.opened = True

            def export_state(self, interface):
                return {"zone": "feclora-pxe-12345678", "restore_zone": "public",
                        "ports": ["9443/tcp"]}

            def close(self, interface):
                self.opened = False

        firewall = Firewall()
        callbacks = []
        server = DeploymentControlServer(
            DeploymentCoordinator(make_job()),
            firewall=firewall, interface="enp1s0",
        )
        try:
            server.start("127.0.0.1", 0, firewall_state_callback=callbacks.append)
            self.assertTrue(callbacks[0]["opened_by_service"])
            self.assertEqual(callbacks[0]["interface"], "enp1s0")
        finally:
            server.stop()
        self.assertEqual(callbacks[-1], None)
        self.assertFalse(firewall.opened)


class ControlFramingTests(unittest.TestCase):
    def test_round_trip_fragmented_socket(self):
        left, right = socket.socketpair()
        try:
            send_control_message(left, {
                "type": "hello", "job_id": JOB_ID, "mac_address": MAC,
            })
            message = receive_control_message(right, expected_type="hello")
            self.assertEqual(message["job_id"], JOB_ID)
            self.assertEqual(message["mac_address"], MAC)
        finally:
            left.close()
            right.close()

    def test_rejects_unknown_message_type(self):
        with self.assertRaisesRegex(DeploymentControlError, "message type"):
            send_control_message(FakeSocket(), {"type": "shell", "command": "id"})

    def test_rejects_oversized_frame(self):
        fake = FakeSocket(struct.pack("!I", 16 * 1024 + 1))
        with self.assertRaisesRegex(DeploymentControlError, "frame length"):
            receive_control_message(fake)

    def test_rejects_duplicate_json_keys(self):
        payload = b'{"type":"hello","type":"result"}'
        fake = FakeSocket(struct.pack("!I", len(payload)) + payload)
        with self.assertRaisesRegex(DeploymentControlError, "duplicate"):
            receive_control_message(fake)

    def test_rejects_nonstandard_json_numeric_constants(self):
        for constant in (b"NaN", b"Infinity", b"-Infinity"):
            with self.subTest(constant=constant):
                payload = b'{"type":"progress","value":' + constant + b"}"
                fake = FakeSocket(struct.pack("!I", len(payload)) + payload)
                with self.assertRaisesRegex(DeploymentControlError, "non-standard JSON constant"):
                    receive_control_message(fake)

    def test_rejects_overflowing_json_float(self):
        payload = b'{"type":"progress","value":1e999}'
        fake = FakeSocket(struct.pack("!I", len(payload)) + payload)
        with self.assertRaisesRegex(DeploymentControlError, "non-finite JSON number"):
            receive_control_message(fake)

    def test_inspect_deployment_job_does_not_send_client_ready(self):
        job = make_job()
        fake = FakeSocket(frame({
            "type": "job", "job": job.to_dict(),
        }))
        with patch("feclora.deployment.control.connect_tcp", return_value=fake):
            inspected = inspect_deployment_job(
                "192.0.2.10", 9443,
                                                mac_address=MAC, job_id=JOB_ID,
            )
        self.assertEqual(inspected.job_id, JOB_ID)
        outgoing = FakeSocket(fake.outgoing)
        request = receive_control_message(outgoing)
        self.assertEqual(request["type"], "inspect")
        self.assertEqual(request["job_id"], JOB_ID)

    def test_plain_tcp_inspection_round_trip_uses_no_tls_or_certificate(self):
        coordinator = DeploymentCoordinator(make_job())
        server = DeploymentControlServer(coordinator)
        host, port = server.start("127.0.0.1", 0)
        try:
            inspected = inspect_deployment_job(
                host, port, mac_address=MAC, job_id=JOB_ID,
            )
            self.assertEqual(inspected.job_id, JOB_ID)
            self.assertEqual(coordinator.clients(), ())
        finally:
            server.stop()

    def test_server_inspection_does_not_register_or_mark_client_ready(self):
        job = make_job()
        coordinator = DeploymentCoordinator(job)
        fake = FakeSocket()
        listener = SimpleNamespace(accept=lambda: (fake, ("192.0.2.20", 40000)))
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server._lock = threading.RLock()
        server._pending_sockets = set()
        server._stop_event = threading.Event()
        server._sessions = {}
        server.coordinator = coordinator
        with patch("feclora.deployment.control.receive_control_message", return_value={
            "type": "inspect", "job_id": JOB_ID, "mac_address": MAC,
        }), patch("feclora.deployment.control.send_control_message") as send:
            result = server.accept_ready_client(listener)
        self.assertIsNone(result)
        self.assertEqual(coordinator.clients(), ())
        self.assertTrue(fake.closed)
        send.assert_called_once()



class ClientJoinTests(unittest.TestCase):
    def test_multicast_interface_provider_is_resolved_after_local_preflight(self):
        job = make_job()
        fake = FakeSocket(frame({
            "type": "job", "job": job.to_dict(),
        }) + frame({
            "type": "start", "job_id": JOB_ID,
            "operation": "restore", "image_id": "golden-image",
        }))
        events = []

        def prepare(_offered):
            events.append("preflight")
            return LocalTargetApproval(
                "/dev/vda", "Local disk", "ERASE /dev/vda",
            )

        def interface():
            events.append("interface")
            return "enp1s0"

        with patch("feclora.deployment.control.connect_tcp", return_value=fake):
            join_deployment(
                "192.0.2.10", 9443, mac_address=MAC, job_id=JOB_ID,
                prepare_local_target=prepare,
                execute_job=lambda offered, connection, approval: (True, "ok"),
                multicast_receive_interface=interface,
            )
        self.assertEqual(events, ["preflight", "interface"])

    def test_client_requires_job_offer_and_explicit_local_target_approval(self):
        job = make_job()
        incoming = frame({
            "type": "job", "job": job.to_dict(),
        }) + frame({
            "type": "start", "job_id": JOB_ID,
            "operation": "restore", "image_id": "golden-image",
        })
        fake = FakeSocket(incoming)
        with patch("feclora.deployment.control.connect_tcp", return_value=fake):
            received, success, detail = join_deployment(
                "192.0.2.10", 9443,
                                                mac_address=MAC, job_id=JOB_ID,
                prepare_local_target=lambda offered: LocalTargetApproval(
                    "/dev/vda", "Samsung SSD 1 TB", "ERASE /dev/vda",
                ),
                execute_job=lambda offered, connection, approval: (True, "restore verified"),
            )
        self.assertEqual(received.job_id, JOB_ID)
        self.assertTrue(success)
        self.assertEqual(detail, "restore verified")
        outgoing = FakeSocket(bytes(fake.outgoing))
        hello = receive_control_message(outgoing, expected_type="hello")
        ready = receive_control_message(outgoing, expected_type="ready")
        self.assertNotIn("certificate_identity", hello)
        result = receive_control_message(outgoing, expected_type="result")
        self.assertTrue(ready["locally_authorized"])
        self.assertNotIn("/dev/", ready["target_description"])
        self.assertTrue(result["success"])

    def test_save_client_announces_symmetric_encryption_choice_in_plain_tcp_hello(self):
        job = make_job(operation="save")
        fake = FakeSocket(frame({
            "type": "job", "job": job.to_dict(),
        }) + frame({
            "type": "start", "job_id": JOB_ID,
            "operation": "save", "image_id": "golden-image",
        }))
        with patch("feclora.deployment.control.connect_tcp", return_value=fake):
            join_deployment(
                "192.0.2.10", 9443,
                                mac_address=MAC, job_id=JOB_ID,
                prepare_local_target=lambda offered: LocalTargetApproval(
                    "/dev/vda", "Source disk", "READ /dev/vda",
                ),
                execute_job=lambda offered, connection, approval: (True, "save verified"),
                image_encrypt=True,
            )
        outgoing = FakeSocket(bytes(fake.outgoing))
        hello = receive_control_message(outgoing, expected_type="hello")
        self.assertTrue(hello["image_encrypt"])
        ready = receive_control_message(outgoing, expected_type="ready")
        self.assertTrue(ready["locally_authorized"])
        result = receive_control_message(outgoing, expected_type="result")
        self.assertTrue(result["success"])

    def test_client_keeps_selected_device_path_local(self):
        job = make_job()
        fake = FakeSocket(frame({
            "type": "job", "job": job.to_dict(),
        }) + frame({
            "type": "start", "job_id": JOB_ID,
            "operation": "restore", "image_id": "golden-image",
        }))
        approval = LocalTargetApproval(
            "/dev/vda", "Virtual disk 1",
            "ERASE /dev/vda",
        )
        observed = []
        with patch("feclora.deployment.control.connect_tcp", return_value=fake):
            join_deployment(
                "192.0.2.10", 9443,
                                                mac_address=MAC, job_id=JOB_ID,
                prepare_local_target=lambda offered: approval,
                execute_job=lambda offered, connection, local: (
                    observed.append(local.device_path) or True, "simulated",
                ),
            )
        self.assertEqual(observed, ["/dev/vda"])
        outgoing = FakeSocket(bytes(fake.outgoing))
        hello = receive_control_message(outgoing, expected_type="hello")
        ready = receive_control_message(outgoing, expected_type="ready")
        result = receive_control_message(outgoing, expected_type="result")
        self.assertNotIn("certificate_identity", hello)
        self.assertNotIn("/dev/vda", json.dumps(ready))
        self.assertTrue(result["success"])

    def test_clone_client_sends_locally_approved_target_binding(self):
        job = make_job(
            operation="clone", image_id=None, source_device="/dev/sda",
        )
        fake = FakeSocket(frame({
            "type": "job", "job": job.to_dict(),
        }) + frame({
            "type": "start", "job_id": JOB_ID,
            "operation": "clone", "image_id": None,
        }))
        approval = LocalTargetApproval(
            "/dev/vdb", "Destination disk",
            "ERASE /dev/vdb",
        )
        with patch("feclora.deployment.control.connect_tcp", return_value=fake):
            join_deployment(
                "192.0.2.10", 9443,
                                                mac_address=MAC, job_id=JOB_ID,
                prepare_local_target=lambda offered: approval,
                execute_job=lambda offered, connection, local: (True, "clone verified"),
            )
        outgoing = FakeSocket(bytes(fake.outgoing))
        receive_control_message(outgoing, expected_type="hello")
        ready = receive_control_message(outgoing, expected_type="ready")
        self.assertEqual(ready["target_device"], "/dev/vdb")
        self.assertTrue(ready["locally_authorized"])
        result = receive_control_message(outgoing, expected_type="result")
        self.assertTrue(result["success"])

    def test_client_rejects_wrong_typed_confirmation_before_ready(self):
        job = make_job()
        fake = FakeSocket(frame({
            "type": "job", "job": job.to_dict(),
        }))
        with patch("feclora.deployment.control.connect_tcp", return_value=fake):
            with self.assertRaisesRegex(DeploymentControlError, "typed target confirmation"):
                join_deployment(
                    "192.0.2.10", 9443,
                                                            mac_address=MAC, job_id=JOB_ID,
                    prepare_local_target=lambda offered: LocalTargetApproval(
                        "/dev/vda", "Virtual disk 1", "ERASE /dev/vdb",
                    ),
                    execute_job=lambda offered, connection, approval: (True, "unexpected"),
                )

    def test_client_refuses_unarmed_or_mismatched_start(self):
        job = make_job()
        fake = FakeSocket(frame({
            "type": "job", "job": job.to_dict(),
        }) + frame({
            "type": "start", "job_id": "wrong",
            "operation": "restore", "image_id": "golden-image",
        }))
        with patch("feclora.deployment.control.connect_tcp", return_value=fake):
            with self.assertRaisesRegex(DeploymentControlError, "did not arm"):
                join_deployment(
                    "192.0.2.10", 9443,
                                                            mac_address=MAC, job_id=JOB_ID,
                    prepare_local_target=lambda offered: LocalTargetApproval(
                        "/dev/vda", "Local virtual disk",
                        "ERASE /dev/vda",
                    ),
                    execute_job=lambda offered, connection, approval: (True, "unexpected"),
                )


class CoordinatorControlTests(unittest.TestCase):
    def _server(self, job):
        coordinator = DeploymentCoordinator(job)
        coordinator.register_client(MAC)
        coordinator.mark_ready(MAC)
        coordinator.arm()
        coordinator.mark_running(MAC)
        server = DeploymentControlServer(
            coordinator,
        )
        fake = FakeSocket()
        server._sessions[MAC] = fake
        return coordinator, server, fake

    def test_collect_results_preserves_concurrent_terminal_failure_on_socket_loss(self):
        coordinator, server, _fake = self._server(make_job(image_id="golden"))
        journal_events = []
        coordinator._event_sink = journal_events.append

        class RacingSocket(FakeSocket):
            def recv(self, count):
                coordinator.report_result(
                    MAC, success=False, detail="receiver verification failed",
                )
                raise ConnectionResetError("socket closed after terminal result")

        server._sessions[MAC] = RacingSocket()
        self.assertEqual(server.collect_results(timeout=1), {MAC: "failed"})
        self.assertEqual(coordinator.clients()[0].state, ClientState.FAILED)
        self.assertEqual(coordinator.clients()[0].detail, "receiver verification failed")
        self.assertEqual(journal_events[-1]["event"], "client_result")
        self.assertEqual(journal_events[-1]["client_state"], "failed")
        self.assertNotIn("client_disconnected", [event["event"] for event in journal_events])

    def test_remote_clone_job_binds_ready_target_and_uses_existing_tcp_session(self):
        job = make_job(
            operation="clone", image_id=None, source_device="/dev/sda",
        )
        coordinator = DeploymentCoordinator(job)
        coordinator.register_client(MAC)
        coordinator.mark_ready(MAC)
        server = DeploymentControlServer(
            coordinator,
        )
        fake = FakeSocket()
        server._sessions[MAC] = fake
        server._target_devices[MAC] = "/dev/vdb"
        header = object()
        with patch("feclora.deployment.control.build_remote_clone_header", return_value=header) as build, \
             patch("feclora.deployment.control.send_remote_disk") as send, \
             patch.object(server, "arm_and_start", return_value=(MAC,)), \
             patch.object(server, "collect_results", return_value={MAC: "succeeded"}):
            result = server.run_remote_clone_job()
        self.assertEqual(result, {MAC: "succeeded"})
        build.assert_called_once_with(
            "/dev/sda", "/dev/vdb", device_type="disk",
        )
        send.assert_called_once()
        self.assertIs(send.call_args.args[0], fake)
        self.assertIs(send.call_args.args[1], header)
        self.assertEqual(send.call_args.kwargs["source_path"], "/dev/sda")
        self.assertEqual(
            send.call_args.kwargs["confirmation"],
            "READ /dev/sda",
        )

    def test_remote_clone_progress_is_persisted_for_interrupted_job_audit(self):
        job = make_job(operation="clone", image_id=None, source_device="/dev/sda")
        coordinator = DeploymentCoordinator(job)
        coordinator.register_client(MAC)
        coordinator.mark_ready(MAC)
        server = DeploymentControlServer(
            coordinator,
        )
        server._sessions[MAC] = FakeSocket()
        server._target_devices[MAC] = "/dev/vdb"
        server._progress_event_sink = Mock()
        server._last_persisted_progress = {}

        def arm():
            coordinator.arm()
            coordinator.mark_running(MAC)
            return (MAC,)

        def send(_socket, _header, *, progress_callback, **_kwargs):
            progress_callback(0, 4096)
            progress_callback(4096, 4096)

        with patch("feclora.deployment.control.build_remote_clone_header", return_value=object()), \
             patch("feclora.deployment.control.send_remote_disk", side_effect=send), \
             patch.object(server, "arm_and_start", side_effect=arm), \
             patch.object(server, "collect_results", return_value={MAC: "succeeded"}):
            self.assertEqual(server.run_remote_clone_job(), {MAC: "succeeded"})

        progress = server._progress_event_sink.call_args_list[-1].args[0]
        self.assertEqual(progress["event"], "client_progress")
        self.assertEqual(progress["client_mac"], MAC)
        self.assertEqual(progress["client_state"], "running")
        self.assertEqual(progress["progress"]["phase"], "clone")
        self.assertEqual(progress["progress"]["completed_bytes"], 4096)
        self.assertEqual(progress["progress"]["total_bytes"], 4096)

    def test_partition_clone_builds_partition_bound_session_header(self):
        job = make_job(
            operation="clone", image_id=None, source_device="/dev/sda1",
            target_type="partition",
        )
        coordinator = DeploymentCoordinator(job)
        coordinator.register_client(MAC)
        coordinator.mark_ready(MAC)
        server = DeploymentControlServer(
            coordinator,
        )
        fake = FakeSocket()
        server._sessions[MAC] = fake
        server._target_devices[MAC] = "/dev/vdb1"
        header = object()
        with patch("feclora.deployment.control.build_remote_clone_header", return_value=header) as build, \
             patch("feclora.deployment.control.send_remote_disk") as send, \
             patch.object(server, "arm_and_start", return_value=(MAC,)), \
             patch.object(server, "collect_results", return_value={MAC: "succeeded"}):
            self.assertEqual(server.run_remote_clone_job(), {MAC: "succeeded"})
        build.assert_called_once_with(
            "/dev/sda1", "/dev/vdb1", device_type="partition",
        )
        send.assert_called_once()

    def test_restore_server_sends_job_bound_transfer_offer_before_image(self):
        coordinator, server, fake = self._server(make_job(image_id="golden"))
        with patch("feclora.deployment.control.send_image_set", return_value="manifest") as send:
            result = server.send_restore_image(
                MAC, "/images", "golden.manifest.json",
            )
        self.assertEqual(result, "manifest")
        offer = receive_control_message(FakeSocket(bytes(fake.outgoing)), expected_type="transfer_offer")
        self.assertEqual(offer["job_id"], JOB_ID)
        self.assertEqual(offer["image_id"], "golden")
        self.assertEqual(send.call_args.kwargs["expected_image_id"], "golden")

    def test_restore_transfer_progress_is_persisted_by_server_without_transport_wrapping(self):
        coordinator, server, _fake = self._server(make_job(image_id="golden"))
        server._progress_event_sink = Mock()
        server._last_persisted_progress = {}
        def transfer(_socket, _repository, _manifest, *, expected_image_id, progress_callback):
            self.assertEqual(expected_image_id, "golden")
            progress_callback(0, 8192)
            progress_callback(4096, 8192)
            progress_callback(8192, 8192)
            return "manifest"
        with patch("feclora.deployment.control.send_image_set", side_effect=transfer) as send:
            result = server.send_restore_image(MAC, "/images", "golden.manifest.json")
        self.assertEqual(result, "manifest")
        self.assertIn("progress_callback", send.call_args.kwargs)
        progress = server.client_progress()[MAC]
        self.assertEqual(progress["phase"], "transfer")
        self.assertEqual(progress["completed_bytes"], 8192)
        self.assertEqual(progress["total_bytes"], 8192)
        saved = server._progress_event_sink.call_args_list[-1].args[0]
        self.assertEqual(saved["progress"]["phase"], "transfer")
        self.assertEqual(saved["progress"]["completed_bytes"], 8192)

    def test_client_disconnect_before_terminal_result_is_recorded_as_disconnected(self):
        coordinator, server, fake = self._server(make_job(image_id="golden"))
        fake.settimeout = Mock()
        fake.close = Mock()
        with patch(
            "feclora.deployment.control.receive_control_message",
            side_effect=ConnectionResetError("peer closed before result"),
        ):
            results = server.collect_results(timeout=5)

        self.assertEqual(results, {MAC: "disconnected"})
        self.assertEqual(coordinator.clients()[0].state, ClientState.DISCONNECTED)
        self.assertIn("result not received", coordinator.clients()[0].detail)
        fake.close.assert_called_once()

    def test_save_server_receives_job_bound_transfer_and_publishes(self):
        coordinator, server, fake = self._server(make_job(operation="save", image_id="golden"))
        fake.incoming.extend(frame({
            "type": "transfer_ready", "job_id": JOB_ID, "image_id": "golden",
        }))
        with patch("feclora.deployment.control.receive_image_set", return_value="/repo/golden.manifest.json") as receive:
            path = server.receive_saved_image(
                MAC, "/repo",
            )
        self.assertEqual(path, "/repo/golden.manifest.json")
        self.assertEqual(receive.call_args.kwargs["expected_image_id"], "golden")
        self.assertEqual(receive.call_args.kwargs["expected_image_type"], "disk")

    def test_direct_repository_save_does_not_receive_or_relay_image_payload(self):
        coordinator, server, fake = self._server(make_job(
            operation="save", image_id="golden", repository_id="client-archive",
        ))
        fake.incoming.extend(frame({
            "type": "transfer_ready", "job_id": JOB_ID, "image_id": "golden",
            "direct_repository": True,
        }))
        with patch("feclora.deployment.control.receive_image_set") as receive:
            result = server.receive_saved_image(MAC, "/unused-coordinator-repository")
        self.assertEqual(result, "")
        receive.assert_not_called()
        self.assertEqual(coordinator.state, JobState.RUNNING)

    def test_save_server_requires_logical_volume_manifest_for_lv_job(self):
        coordinator, server, fake = self._server(make_job(
            operation="save", image_id="golden", target_type="logical_volume",
        ))
        fake.incoming.extend(frame({
            "type": "transfer_ready", "job_id": JOB_ID, "image_id": "golden",
        }))
        with patch("feclora.deployment.control.receive_image_set", return_value="/repo/golden.manifest.json") as receive:
            path = server.receive_saved_image(MAC, "/repo")
        self.assertEqual(path, "/repo/golden.manifest.json")
        self.assertEqual(receive.call_args.kwargs["expected_image_type"], "logical_volume")

    def test_save_server_commits_destination_before_returning_transfer_success(self):
        coordinator, server, fake = self._server(make_job(operation="save", image_id="golden"))
        fake.incoming.extend(frame({
            "type": "transfer_ready", "job_id": JOB_ID, "image_id": "golden",
        }))
        committed = []
        with patch("feclora.deployment.control.receive_image_set", return_value="/repo/golden.manifest.json"):
            path = server.receive_saved_image(MAC, "/repo", on_received=committed.append)
        self.assertEqual(path, "/repo/golden.manifest.json")
        self.assertEqual(committed, [path])
        self.assertEqual(coordinator.state, JobState.RUNNING)

    def test_save_server_marks_job_failed_when_destination_commit_fails(self):
        coordinator, server, fake = self._server(make_job(operation="save", image_id="golden"))
        fake.incoming.extend(frame({
            "type": "transfer_ready", "job_id": JOB_ID, "image_id": "golden",
        }))
        def reject_commit(_path):
            raise RuntimeError("S3 commit failed")
        with patch("feclora.deployment.control.receive_image_set", return_value="/repo/golden.manifest.json"):
            with self.assertRaisesRegex(DeploymentControlError, "destination repository"):
                server.receive_saved_image(MAC, "/repo", on_received=reject_commit)
        self.assertEqual(coordinator.state, JobState.FAILED)

    def test_save_server_records_client_failure_before_transfer(self):
        coordinator, server, fake = self._server(make_job(operation="save"))
        fake.incoming.extend(frame({
            "type": "result", "job_id": JOB_ID, "success": False,
            "detail": "capture rejected locally",
        }))
        self.assertEqual(
            server.receive_saved_image(MAC, "/repo"),
            "",
        )
        self.assertEqual(coordinator.state, JobState.FAILED)
        self.assertEqual(server.collect_results(), {MAC: "failed"})

    def test_control_listener_scopes_port_and_restores_firewall(self):
        firewall = Mock()
        firewall.is_open.return_value = False
        server = DeploymentControlServer(
            DeploymentCoordinator(make_job()),
            firewall=firewall, interface="enp1s0",
        )
        _host, port = server.start("127.0.0.1", 0)
        firewall.open.assert_called_once_with(
            "enp1s0", [f"{port}/tcp"], include_tftp=False,
        )
        server.stop()
        firewall.close.assert_called_once_with("enp1s0")

    def test_control_listener_adds_only_its_port_to_existing_pxe_zone(self):
        firewall = unittest.mock.Mock()
        firewall.is_open.return_value = True
        firewall.add_ports.side_effect = lambda interface, ports: tuple(ports)
        server = DeploymentControlServer(
            DeploymentCoordinator(make_job()),
            firewall=firewall, interface="enp1s0",
        )
        _host, port = server.start("127.0.0.1", 0)
        firewall.add_ports.assert_called_once_with("enp1s0", [f"{port}/tcp"])
        server.stop()
        firewall.remove_ports.assert_called_once_with("enp1s0", (f"{port}/tcp",))
        firewall.close.assert_not_called()

    def test_single_client_restore_orchestrator_arms_then_sends_and_collects(self):
        coordinator, server, fake = self._server_ready(make_job(image_id="golden"))
        with patch.object(server, "send_restore_image") as send, \
             patch.object(server, "collect_results", return_value={MAC: "succeeded"}) as collect:
            result = server.run_one_client_job(
                "/images", manifest_path="golden.manifest.json",
            )
        self.assertEqual(result, {MAC: "succeeded"})
        send.assert_called_once_with(
            MAC, "/images", "golden.manifest.json",
        )
        collect.assert_called_once()

    def _server_ready(self, job):
        coordinator = DeploymentCoordinator(job)
        coordinator.register_client(MAC)
        coordinator.mark_ready(MAC)
        server = DeploymentControlServer(
            coordinator,
        )
        fake = FakeSocket()
        server._sessions[MAC] = fake
        return coordinator, server, fake

    def test_server_arms_and_tracks_selected_ready_client(self):
        coordinator = DeploymentCoordinator(make_job())
        coordinator.register_client(MAC)
        coordinator.mark_ready(MAC)
        server = DeploymentControlServer(
            coordinator,
        )
        fake = FakeSocket()
        server._sessions[MAC] = fake
        self.assertEqual(server.arm_and_start(), (MAC,))
        self.assertEqual(coordinator.state, JobState.RUNNING)
        outgoing = FakeSocket(bytes(fake.outgoing))
        start = receive_control_message(outgoing, expected_type="start")
        self.assertEqual(start["job_id"], JOB_ID)
        self.assertEqual(start["operation"], "restore")



class UnicastCloneControlTests(unittest.TestCase):
    def test_remote_clone_streams_to_each_ready_client_with_independent_target(self):
        mac2 = "52:54:00:12:34:57"
        job = make_job(
            operation="clone", image_id=None, source_device="/dev/sdz",
            target_type="disk", authorized_clients=[MAC, mac2],
        )
        clients = [
            SimpleNamespace(mac_address=MAC, state=ClientState.READY),
            SimpleNamespace(mac_address=mac2, state=ClientState.READY),
        ]
        coordinator = Mock()
        coordinator.job = job
        coordinator.clients.return_value = clients
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        socket_a, socket_b = Mock(), Mock()
        server._sessions = {MAC: socket_a, mac2: socket_b}
        server._target_devices = {MAC: "/dev/vda", mac2: "/dev/vdb"}
        server._progress = {}
        server._record_transfer_failure = Mock()

        with (
            patch("feclora.deployment.control.build_remote_clone_header",
                  side_effect=lambda source, target, device_type: (source, target, device_type)) as build_header,
            patch("feclora.deployment.control.send_remote_disk") as send_disk,
            patch.object(server, "arm_and_start", return_value=(MAC, mac2)) as arm,
            patch.object(server, "collect_results", return_value={MAC: "succeeded", mac2: "succeeded"}) as collect,
        ):
            result = server.run_remote_clone_job(operation_log_path="/tmp/operations.jsonl")

        self.assertEqual(result, {MAC: "succeeded", mac2: "succeeded"})
        arm.assert_called_once_with()
        self.assertEqual(build_header.call_count, 2)
        self.assertEqual(send_disk.call_count, 2)
        calls = {call.args[0]: call for call in send_disk.call_args_list}
        self.assertEqual(set(calls), {socket_a, socket_b})
        self.assertEqual(calls[socket_a].args[1], ("/dev/sdz", "/dev/vda", "disk"))
        self.assertEqual(calls[socket_b].args[1], ("/dev/sdz", "/dev/vdb", "disk"))
        for call in calls.values():
            self.assertEqual(call.kwargs["source_path"], "/dev/sdz")
            self.assertEqual(call.kwargs["confirmation"], "READ /dev/sdz")
            self.assertEqual(call.kwargs["operation_log_path"], "/tmp/operations.jsonl")
        collect.assert_called_once_with(timeout=86400)
        server._record_transfer_failure.assert_not_called()

    def test_remote_clone_rejects_below_threshold_before_arming(self):
        mac2 = "52:54:00:12:34:57"
        job = make_job(
            operation="clone", image_id=None, source_device="/dev/sdz",
            target_type="disk", authorized_clients=[MAC, mac2],
        )
        coordinator = Mock()
        coordinator.job = job
        coordinator.clients.return_value = [
            SimpleNamespace(mac_address=MAC, state=ClientState.READY),
        ]
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        server._sessions = {MAC: Mock()}
        server._target_devices = {MAC: "/dev/vda"}
        with patch.object(server, "arm_and_start") as arm:
            with self.assertRaisesRegex(DeploymentControlError, "at least 2 READY Client"):
                server.run_remote_clone_job()
        arm.assert_not_called()


class PartialMultiClientResultTests(unittest.TestCase):
    def test_collect_results_preserves_partial_multiclient_restore_outcomes(self):
        mac2 = "52:54:00:12:34:57"
        coordinator = DeploymentCoordinator(make_job(authorized_clients=[MAC, mac2]))
        for mac in (MAC, mac2):
            coordinator.register_client(mac)
            coordinator.mark_ready(mac)
        coordinator.arm()
        for mac in (MAC, mac2):
            coordinator.mark_running(mac)

        successful_result = frame({
            "type": "result", "job_id": JOB_ID,
            "success": True, "detail": "image verified",
        })
        sockets = {
            MAC: FakeSocket(successful_result),
            mac2: FakeSocket(),
        }
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        server._sessions = sockets
        server._progress = {}
        server._last_persisted_progress = {}
        server._progress_event_sink = None

        results = server.collect_results(timeout=1)

        self.assertEqual(results, {MAC: "succeeded", mac2: "disconnected"})
        states = {record.mac_address: record.state for record in coordinator.clients()}
        self.assertEqual(states[MAC], ClientState.SUCCEEDED)
        self.assertEqual(states[mac2], ClientState.DISCONNECTED)
        self.assertEqual(coordinator.state, JobState.FAILED)
        self.assertTrue(all(sock.closed for sock in sockets.values()))


class CancelControlTests(unittest.TestCase):
    def test_socket_close_failure_does_not_skip_peer_cancellation(self):
        coordinator = Mock()
        coordinator.job = SimpleNamespace(job_id=JOB_ID)

        class CloseFailureSocket:
            def close(self):
                raise OSError("socket already closed")

        first = CloseFailureSocket()
        second = Mock()
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        server._sessions = {MAC: first, "52:54:00:12:34:57": second}
        server._target_devices = {}

        with patch("feclora.deployment.control.send_control_message") as send:
            server.cancel()

        coordinator.cancel.assert_called_once_with()
        self.assertEqual(send.call_count, 2)
        second.close.assert_called_once_with()


    def test_cancel_marks_connected_clients_disconnected_in_durable_state(self):
        from feclora.deployment.coordinator import (
            ClientState, DeploymentCoordinator, JobState,
        )

        events = []
        second_mac = "52:54:00:12:34:57"
        coordinator = DeploymentCoordinator(
            make_job(authorized_clients=[MAC, second_mac]), event_sink=events.append,
        )
        for mac in (MAC, second_mac):
            coordinator.register_client(mac)
            coordinator.mark_ready(mac)
        first, second = Mock(), Mock()
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        server._sessions = {MAC: first, "52:54:00:12:34:57": second}
        server._target_devices = {MAC: "/dev/vda"}

        with patch("feclora.deployment.control.send_control_message"):
            server.cancel()

        self.assertEqual(coordinator.state, JobState.CANCELLED)
        self.assertEqual(
            {record.state for record in coordinator.clients()},
            {ClientState.DISCONNECTED},
        )
        self.assertTrue(all(
            event.get("event") == "client_disconnected"
            and event.get("job_state") == JobState.CANCELLED.value
            for event in events[-2:]
        ))
        self.assertEqual(server._sessions, {})
        self.assertEqual(server._target_devices, {})
        first.close.assert_called_once_with()
        second.close.assert_called_once_with()




class AutomaticTransportNegotiationTests(unittest.TestCase):
    def _server(self, macs, capabilities):
        job = make_job(
            transport="auto", authorized_clients=macs,
            multicast_group="239.192.12.20", multicast_port=12000,
        )
        coordinator = Mock()
        coordinator.job = job
        coordinator.clients.return_value = [
            SimpleNamespace(mac_address=mac, state=ClientState.READY) for mac in macs
        ]
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        server._client_multicast_capability = dict(zip(macs, capabilities))
        server._sessions = {mac: FakeSocket() for mac in macs}
        return server

    def test_single_client_uses_unicast_without_multicast_probe(self):
        server = self._server([MAC], [True])
        with (
            patch.object(server, "run_unicast_restore_job", return_value={"single": "succeeded"}) as unicast,
            patch.object(server, "run_multicast_restore_job") as multicast,
        ):
            result = server.run_auto_restore_job("/repo", "/repo/image.manifest.json", udpcast_config=Mock())
        self.assertEqual(result, {"single": "succeeded"})
        unicast.assert_called_once_with(
            "/repo", "/repo/image.manifest.json", result_timeout=86400,
            negotiated_transport="unicast",
        )
        multicast.assert_not_called()

    def test_any_client_without_multicast_capability_selects_unicast(self):
        second = "52:54:00:12:34:57"
        server = self._server([MAC, second], [True, False])
        with (
            patch.object(server, "run_unicast_restore_job", return_value={"all": "succeeded"}) as unicast,
            patch.object(server, "run_multicast_restore_job") as multicast,
        ):
            result = server.run_auto_restore_job("/repo", "/repo/image.manifest.json", udpcast_config=Mock())
        self.assertEqual(result, {"all": "succeeded"})
        unicast.assert_called_once()
        multicast.assert_not_called()

    def test_client_uses_transport_selected_in_start_before_execute(self):
        job = make_job(
            transport="auto", multicast_group="239.192.12.20", multicast_port=12000,
        )
        connection = FakeSocket()
        messages = [
            {"type": "job", "job": job.to_dict()},
            {"type": "start", "job_id": JOB_ID, "operation": "restore",
             "image_id": "golden-image", "transport": "unicast"},
        ]
        executed = []
        with (
            patch("feclora.deployment.control.connect_tcp", return_value=connection),
            patch("feclora.deployment.control.receive_control_message", side_effect=messages),
            patch("feclora.deployment.control.send_control_message"),
        ):
            result = join_deployment(
                "192.0.2.1", 9000, mac_address=MAC, job_id=JOB_ID,
                prepare_local_target=lambda _job: LocalTargetApproval(
                    "/dev/sda", "approved disk", "ERASE /dev/sda",
                ),
                execute_job=lambda selected, _connection, _approval: (
                    executed.append(selected.transport) or True, "ok",
                ),
            )
        self.assertEqual(executed, ["unicast"])
        self.assertEqual(result[0].transport, "unicast")
        self.assertTrue(result[1])


    def test_client_reports_negative_probe_and_remains_ready_for_unicast_start(self):
        job = make_job(
            transport="auto", multicast_group="239.192.12.20", multicast_port=12000,
        )
        connection = FakeSocket()
        messages = [
            {"type": "job", "job": job.to_dict()},
            {"type": "multicast_probe", "job_id": JOB_ID,
             "group": job.multicast_group, "port": 12002, "nonce": "a" * 48},
            {"type": "start", "job_id": JOB_ID, "operation": "restore",
             "image_id": "golden-image", "transport": "unicast"},
        ]
        sent = []
        executed = []
        with (
            patch("feclora.deployment.control.connect_tcp", return_value=connection),
            patch("feclora.deployment.control.receive_control_message", side_effect=messages),
            patch("feclora.deployment.control.send_control_message", side_effect=lambda _sock, message: sent.append(message)),
        ):
            result = join_deployment(
                "192.0.2.1", 9000, mac_address=MAC, job_id=JOB_ID,
                prepare_local_target=lambda _job: LocalTargetApproval(
                    "/dev/sda", "approved disk", "ERASE /dev/sda",
                ),
                execute_job=lambda selected, _connection, _approval: (
                    executed.append(selected.transport) or True, "ok",
                ),
            )
        self.assertEqual(executed, ["unicast"])
        self.assertEqual(result[0].transport, "unicast")
        self.assertTrue(any(message.get("type") == "multicast_listening"
                            and message.get("ready") is False for message in sent))
        self.assertTrue(any(message.get("type") == "multicast_received"
                            and message.get("received") is False for message in sent))


    def test_all_capable_clients_attempt_multicast_probe(self):
        second = "52:54:00:12:34:57"
        server = self._server([MAC, second], [True, True])
        config = Mock()
        with (
            patch.object(server, "run_multicast_restore_job", return_value={"all": "succeeded"}) as multicast,
            patch.object(server, "run_unicast_restore_job") as unicast,
        ):
            result = server.run_auto_restore_job("/repo", "/repo/image.manifest.json", udpcast_config=config)
        self.assertEqual(result, {"all": "succeeded"})
        multicast.assert_called_once_with(
            "/repo", "/repo/image.manifest.json", udpcast_config=config,
            result_timeout=86400,
        )
        unicast.assert_not_called()


class MulticastRestoreControlTests(unittest.TestCase):

    def test_multicast_probe_failure_never_arms_or_sends_payload(self):
        job = make_job(
            transport="multicast", authorized_clients=[MAC],
            multicast_group="239.192.12.20", multicast_port=12000,
        )
        coordinator = Mock()
        coordinator.job = job
        coordinator.clients.return_value = [
            SimpleNamespace(mac_address=MAC, state=ClientState.READY),
        ]
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        server._sessions = {MAC: Mock()}
        server.firewall = Mock()
        server.interface = "enp1s0"
        config = UDPcastConfig(
            "enp1s0", job.multicast_group, "239.192.12.21",
            portbase=job.multicast_port, min_receivers=1,
        )
        manifest = SimpleNamespace(
            image_id="golden-image", image_type="disk",
            artifacts=(SimpleNamespace(filename="image.raw", encryption="none"),),
        )
        with tempfile.TemporaryDirectory() as directory:
            manifest_path = os.path.join(directory, "golden-image.manifest.json")
            with open(manifest_path, "wb") as stream:
                stream.write(b"{}")
            with open(os.path.join(directory, "image.raw"), "wb") as stream:
                stream.write(b"payload")
            with (
                patch("feclora.deployment.control.ImageManifest.from_json", return_value=manifest),
                patch("feclora.deployment.control.verify_artifact_file"),
                patch.object(server, "_verify_multicast_receivers",
                             side_effect=DeploymentControlError("multicast probe failed")) as probe,
                patch.object(server, "arm_and_start") as arm,
                patch("feclora.deployment.control.send_multicast_artifact") as send_data,
            ):
                with self.assertRaisesRegex(DeploymentControlError, "multicast probe failed"):
                    server.run_multicast_restore_job(directory, manifest_path, udpcast_config=config)
        probe.assert_called_once_with(config, allow_fallback=False)
        arm.assert_not_called()
        send_data.assert_not_called()

    def test_negative_multicast_ack_keeps_every_ready_control_session(self):
        second_mac = "52:54:00:12:34:57"
        job = make_job(
            transport="auto", authorized_clients=[MAC, second_mac],
            multicast_group="239.192.12.20", multicast_port=12000,
        )
        coordinator = Mock()
        coordinator.job = job
        coordinator.clients.return_value = [
            SimpleNamespace(mac_address=MAC, state=ClientState.READY),
            SimpleNamespace(mac_address=second_mac, state=ClientState.READY),
        ]
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        first, second = FakeSocket(), FakeSocket()
        server._sessions = {MAC: first, second_mac: second}
        server.firewall = Mock()
        server.firewall.is_open.return_value = True
        server.firewall.add_ports.return_value = ("12002/udp",)
        server.interface = "enp1s0"
        config = UDPcastConfig(
            "enp1s0", job.multicast_group, "239.192.12.21",
            portbase=job.multicast_port, min_receivers=2,
        )
        responses = [
            {"type": "multicast_listening", "job_id": JOB_ID, "nonce": "b" * 48, "ready": True},
            {"type": "multicast_listening", "job_id": JOB_ID, "nonce": "b" * 48, "ready": True},
            {"type": "multicast_received", "job_id": JOB_ID, "nonce": "b" * 48, "received": True},
            {"type": "multicast_received", "job_id": JOB_ID, "nonce": "b" * 48, "received": False},
        ]
        sender = Mock()
        with (
            patch("feclora.deployment.control.secrets.token_hex", return_value="b" * 48),
            patch("feclora.deployment.control.discover_interface_addresses",
                  return_value=[SimpleNamespace(address="192.0.2.1")]),
            patch("feclora.deployment.control.socket.socket", return_value=sender),
            patch("feclora.deployment.control.send_control_message"),
            patch("feclora.deployment.control.receive_control_message", side_effect=responses),
        ):
            verified = server._verify_multicast_receivers(config, allow_fallback=True)
        self.assertEqual(verified, ())
        self.assertEqual(server._sessions, {MAC: first, second_mac: second})
        coordinator.disconnect_client.assert_not_called()
        first.close()
        second.close()
        server.firewall.remove_ports.assert_called_once_with("enp1s0", ("12002/udp",))


    def test_automatic_multicast_probe_failure_falls_back_without_dropping_sessions(self):
        second_mac = "52:54:00:12:34:57"
        job = make_job(
            transport="auto", authorized_clients=[MAC, second_mac],
            multicast_group="239.192.12.20", multicast_port=12000,
        )
        coordinator = Mock()
        coordinator.job = job
        coordinator.clients.return_value = [
            SimpleNamespace(mac_address=MAC, state=ClientState.READY),
            SimpleNamespace(mac_address=second_mac, state=ClientState.READY),
        ]
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        first, second = FakeSocket(), FakeSocket()
        server._sessions = {MAC: first, second_mac: second}
        server.interface = "enp1s0"
        config = UDPcastConfig(
            "enp1s0", job.multicast_group, "239.192.12.21",
            portbase=job.multicast_port, min_receivers=2,
        )
        manifest = SimpleNamespace(
            image_id="golden-image", image_type="disk",
            artifacts=(SimpleNamespace(filename="image.raw", encryption="none"),),
        )
        with tempfile.TemporaryDirectory() as directory:
            manifest_path = os.path.join(directory, "golden-image.manifest.json")
            with open(manifest_path, "wb") as stream:
                stream.write(b"{}")
            with open(os.path.join(directory, "image.raw"), "wb") as stream:
                stream.write(b"payload")
            with (
                patch("feclora.deployment.control.ImageManifest.from_json", return_value=manifest),
                patch("feclora.deployment.control.verify_artifact_file"),
                patch.object(server, "_verify_multicast_receivers", return_value=()) as probe,
                patch.object(server, "run_unicast_restore_job", return_value={"all": "succeeded"}) as unicast,
                patch("feclora.deployment.control.send_multicast_artifact") as send_data,
            ):
                result = server.run_multicast_restore_job(
                    directory, manifest_path, udpcast_config=config,
                )
        self.assertEqual(result, {"all": "succeeded"})
        probe.assert_called_once_with(config, allow_fallback=True)
        unicast.assert_called_once_with(
            directory, manifest_path, result_timeout=86400,
            negotiated_transport="unicast",
        )
        self.assertEqual(server._sessions, {MAC: first, second_mac: second})
        send_data.assert_not_called()


    def test_server_arms_clients_and_sends_each_artifact_once(self):
        second_mac = "52:54:00:12:34:57"
        job = make_job(
            transport="multicast", authorized_clients=[MAC, second_mac],
            multicast_group="239.192.12.20", multicast_port=12000,
        )
        coordinator = Mock()
        coordinator.job = job
        coordinator.clients.return_value = [
            SimpleNamespace(mac_address=MAC, state=ClientState.READY),
            SimpleNamespace(mac_address=second_mac, state=ClientState.READY),
        ]
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server.coordinator = coordinator
        server._lock = threading.RLock()
        server._sessions = {MAC: Mock(), second_mac: Mock()}
        server.firewall = Mock()
        config = UDPcastConfig(
            "enp1s0", job.multicast_group, "239.192.12.21",
            portbase=job.multicast_port, min_receivers=2,
        )
        manifest = SimpleNamespace(
            image_id="golden-image", image_type="disk",
            artifacts=(SimpleNamespace(filename="image.raw", encryption="none"),),
        )
        with tempfile.TemporaryDirectory() as directory:
            manifest_path = os.path.join(directory, "golden-image.manifest.json")
            with open(manifest_path, "wb") as stream:
                stream.write(b"{}")
            with open(os.path.join(directory, "image.raw"), "wb") as stream:
                stream.write(b"payload")
            with (
                patch("feclora.deployment.control.ImageManifest.from_json", return_value=manifest),
                patch("feclora.deployment.control.verify_artifact_file"),
                patch("feclora.deployment.control.send_control_message"),
                patch("feclora.deployment.control.send_multicast_artifact") as send_data,
                patch.object(server, "_verify_multicast_receivers", return_value=(MAC, second_mac)) as probe,
                patch.object(server, "arm_and_start", return_value=(MAC, second_mac)),
                patch.object(server, "collect_results", return_value={MAC: "succeeded", second_mac: "succeeded"}),
            ):
                results = server.run_multicast_restore_job(
                    directory, manifest_path, udpcast_config=config,
                )
        self.assertEqual(len(results), 2)
        send_data.assert_called_once()
        self.assertEqual(send_data.call_args.args[0], coordinator)
        self.assertEqual(send_data.call_args.args[3].min_receivers, 1)
        self.assertEqual(send_data.call_args.kwargs["firewall"], server.firewall)


class InteractivePxeSocketIntegrationTests(unittest.TestCase):
    def test_interactive_pxe_real_socket_reaches_ready_only_after_local_approval(self):
        job = DeploymentJob.from_dict({
            "schema_version": 2, "job_id": JOB_ID, "operation": "restore",
            "image_id": "golden-image", "target_type": "disk",
            "authorized_clients": [], "network_interface": "auto",
            "transport": "unicast", "start_policy": "manual",
            "repository_id": "primary", "confirm_destructive": True,
            "boot_method": "pxe", "admission_mode": "interactive",
            "max_clients": 4, "max_duration_seconds": 120,
            "source_size_bytes": None, "logical_sector_size": None,
        })
        coordinator = DeploymentCoordinator(job)
        coordinator.set_admitted_client_count(1)
        coordinator.close_admission()
        server = DeploymentControlServer(
            coordinator, pxe_admission_check=lambda mac: mac == MAC,
        )
        host, port = server.start("127.0.0.1", 0)
        approved = threading.Event()
        result = {}
        errors = []

        def prepare_target(received_job):
            self.assertEqual(received_job.job_id, JOB_ID)
            self.assertEqual(coordinator.clients()[0].state, ClientState.CONNECTED)
            approval = LocalTargetApproval(
                "/dev/sda", "Test disk", "ERASE /dev/sda",
            )
            approved.set()
            return approval

        def run_client():
            try:
                result["value"] = join_deployment(
                    host, port, mac_address=MAC, job_id=JOB_ID,
                    prepare_local_target=prepare_target,
                    execute_job=lambda _job, _connection, approval: (
                        True, f"restored to {approval.device_path}",
                    ),
                    timeout=5,
                )
            except Exception as exc:
                errors.append(exc)

        client = threading.Thread(target=run_client, daemon=True)
        try:
            client.start()
            self.assertTrue(approved.wait(5), "client did not request local target approval")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                records = coordinator.clients()
                if records and records[0].state is ClientState.READY:
                    break
                time.sleep(0.01)
            self.assertEqual(coordinator.clients()[0].state, ClientState.READY)
            self.assertEqual(coordinator.state, JobState.CREATED)
            self.assertEqual(server.arm_and_start(), (MAC,))
            self.assertEqual(server.collect_results(), {MAC: "succeeded"})
            client.join(5)
            self.assertFalse(client.is_alive(), "client did not finish after START")
            self.assertEqual(errors, [])
            self.assertTrue(result["value"][1])
            self.assertEqual(result["value"][2], "restored to /dev/sda")
        finally:
            server.stop()
            client.join(5)


    def test_interactive_pxe_missing_local_approval_never_reaches_ready(self):
        job = DeploymentJob.from_dict({
            "schema_version": 2, "job_id": JOB_ID, "operation": "restore",
            "image_id": "golden-image", "target_type": "disk",
            "authorized_clients": [], "network_interface": "auto",
            "transport": "unicast", "start_policy": "manual",
            "repository_id": "primary", "confirm_destructive": True,
            "boot_method": "pxe", "admission_mode": "interactive",
            "max_clients": 4, "max_duration_seconds": 120,
            "source_size_bytes": None, "logical_sector_size": None,
        })
        coordinator = DeploymentCoordinator(job)
        coordinator.set_admitted_client_count(1)
        coordinator.close_admission()
        server = DeploymentControlServer(
            coordinator, pxe_admission_check=lambda mac: mac == MAC,
        )
        host, port = server.start("127.0.0.1", 0)
        errors = []

        def run_client():
            try:
                join_deployment(
                    host, port, mac_address=MAC, job_id=JOB_ID,
                    prepare_local_target=lambda _job: None,
                    execute_job=lambda *_args: (True, "must not execute"),
                    timeout=5,
                )
            except Exception as exc:
                errors.append(exc)

        client = threading.Thread(target=run_client, daemon=True)
        try:
            client.start()
            client.join(5)
            self.assertFalse(client.is_alive(), "client did not reject missing local approval")
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], DeploymentControlError)
            self.assertIn("LocalTargetApproval", str(errors[0]))
            self.assertFalse(any(
                record.state is ClientState.READY for record in coordinator.clients()
            ))
            self.assertEqual(coordinator.state, JobState.CREATED)
        finally:
            server.stop()
            client.join(5)


if __name__ == "__main__":
    unittest.main()
