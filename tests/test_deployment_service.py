import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from types import SimpleNamespace

from feclora.deployment.coordinator import ClientState, JobState
from feclora.deployment.service import DeploymentService, DeploymentServiceError, recover_stale_ipc_socket


class FakeCoordinator:
    def __init__(self, state=JobState.CREATED, clients=(), job=None):
        self.state = state
        self._clients = tuple(clients)
        self.job = job

    def clients(self):
        return self._clients

    def can_start(self):
        ready = sum(client.state is ClientState.READY for client in self._clients)
        if self.state is not JobState.CREATED or ready == 0:
            return False
        if self.job is None or self.job.start_policy == "manual":
            return True
        if self.job.start_policy == "expected_clients":
            return ready >= self.job.minimum_ready_clients
        if self.job.start_policy == "automatic":
            ready_macs = {
                client.mac_address for client in self._clients
                if client.state is ClientState.READY
            }
            return ready_macs == set(self.job.authorized_clients)
        return True


class FakeControl:
    bound_address = ("192.0.2.10", 9443)
    listener_errors = []

    def __init__(self, coordinator):
        self.cancelled = False
        self.coordinator = coordinator

    def cancel(self):
        self.cancelled = True
        self.coordinator.state = JobState.CANCELLED

    def client_progress(self):
        return {}


class FakeThread:
    instances = []

    def __init__(self, *, target, name, daemon):
        self.target = target
        self.name = name
        self.daemon = daemon
        self.started = False
        self.instances.append(self)

    def start(self):
        self.started = True

    def is_alive(self):
        return self.started


def make_service(transport="unicast", clients=()):
    service = DeploymentService.__new__(DeploymentService)
    service.job = SimpleNamespace(
        job_id="12345678-1234-4234-8234-123456789abc",
        operation="restore", image_id="image-1", transport=transport,
        start_policy="manual", minimum_ready_clients=1, expected_clients=None, start_deadline=None,
        authorized_clients=tuple(item.mac_address for item in clients),
        network_interface="enp1s0",
        multicast_group="239.10.10.10",
    )
    service.coordinator = FakeCoordinator(clients=clients, job=service.job)
    service.control = FakeControl(service.coordinator)
    service.server_interface = "enp1s0"
    service._worker = None
    service._worker_lock = threading.RLock()
    service._stop_event = threading.Event()
    service._arm_requested = False
    service._last_error = None
    service._run_job = lambda: None
    return service


def _fd_is_open(fd):
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False


class DeploymentServiceCommandTests(unittest.TestCase):
    def setUp(self):
        FakeThread.instances.clear()

    def test_status_includes_per_client_progress(self):
        client = SimpleNamespace(mac_address="02:00:00:00:00:01", state=ClientState.RUNNING, detail=None)
        service = make_service(clients=(client,))
        progress = {
            client.mac_address: {
                "phase": "restore", "completed_bytes": 1024,
                "total_bytes": 4096, "bytes_per_second": 512.0,
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        }
        service.control.client_progress = mock.Mock(return_value=progress)
        status = service._status()
        self.assertEqual(status["clients"][0]["progress"]["completed_bytes"], 1024)
        service.control.client_progress.assert_called_once_with()


    def test_physical_multicast_clone_dispatches_to_dedicated_control_engine(self):
        client_macs = ("52:54:00:12:34:56", "52:54:00:12:34:57")
        clients = tuple(
            SimpleNamespace(mac_address=mac, state=ClientState.READY, detail=None)
            for mac in client_macs
        )
        service = make_service(transport="multicast", clients=clients)
        service.job.operation = "clone"
        service.job.source_device = "/dev/sda"
        service.job.authorized_clients = client_macs
        udpcast = object()
        with mock.patch(
            "feclora.deployment.service.udpcast_config_for_job", return_value=udpcast,
        ) as config_for_job, mock.patch.object(
            service.control, "run_physical_multicast_clone_job", create=True,
        ) as run_clone:
            DeploymentService._run_job(service)
        config_for_job.assert_called_once_with(
            service.job, min_receivers=2, network_interface="enp1s0",
        )
        run_clone.assert_called_once_with(udpcast_config=udpcast)

    def test_automatic_service_arms_once_after_all_selected_clients_are_ready(self):
        first = SimpleNamespace(mac_address="52:54:00:12:34:56", state=ClientState.READY, detail=None)
        second = SimpleNamespace(mac_address="52:54:00:12:34:57", state=ClientState.CONNECTED, detail=None)
        service = make_service(clients=(first, second))
        service.job.start_policy = "automatic"
        service.job.authorized_clients = (first.mac_address, second.mac_address)
        with mock.patch("feclora.deployment.service.threading.Thread", FakeThread):
            self.assertFalse(service._maybe_auto_arm())
            self.assertFalse(service._arm_requested)
            service.coordinator._clients = (
                first,
                SimpleNamespace(mac_address=second.mac_address, state=ClientState.READY, detail=None),
            )
            self.assertTrue(service._maybe_auto_arm())
            self.assertFalse(service._maybe_auto_arm())
        self.assertTrue(service._arm_requested)
        self.assertEqual(len(FakeThread.instances), 1)
        self.assertTrue(FakeThread.instances[0].started)

    def test_arm_requires_exact_job_specific_confirmation(self):
        client = SimpleNamespace(mac_address="02:00:00:00:00:01", state=ClientState.READY, detail=None)
        service = make_service(clients=(client,))
        with mock.patch("feclora.deployment.service.threading.Thread", FakeThread):
            with self.assertRaisesRegex(DeploymentServiceError, "exact job-specific"):
                service._handle_ipc("arm", {
                    "job_id": service.job.job_id, "confirmation": "ARM wrong",
                })

    def test_clone_arm_requires_source_and_device_confirmation(self):
        mac = "02:00:00:00:00:01"
        client = SimpleNamespace(mac_address=mac, state=ClientState.READY, detail=None)
        service = make_service(clients=(client,))
        service.job.operation = "clone"
        service.job.source_device = "/dev/sda"
        expected = (
            "ARM " + service.job.job_id
            + " AND READ /dev/sda"
        )
        with self.assertRaisesRegex(DeploymentServiceError, "exact job-specific"):
            service._handle_ipc("arm", {
                "job_id": service.job.job_id,
                "confirmation": "ARM " + service.job.job_id,
            })
        with mock.patch("feclora.deployment.service.threading.Thread", FakeThread):
            result = service._handle_ipc("arm", {
                "job_id": service.job.job_id, "confirmation": expected,
            })
        self.assertTrue(result["accepted"])
        self.assertTrue(service._arm_requested)

    def test_arm_requires_every_authorized_client_ready(self):
        client = SimpleNamespace(mac_address="02:00:00:00:00:01", state=ClientState.CONNECTED, detail=None)
        service = make_service(clients=(client,))
        with self.assertRaisesRegex(DeploymentServiceError, "READY"):
            service._handle_ipc("arm", {
                "job_id": service.job.job_id,
                "confirmation": "ARM " + service.job.job_id,
            })

    def test_arm_worker_start_failure_resets_arm_state(self):
        client = SimpleNamespace(mac_address="02:00:00:00:00:01", state=ClientState.READY, detail=None)
        service = make_service(clients=(client,))
        class BrokenThread(FakeThread):
            def start(self):
                raise RuntimeError("thread resources exhausted")
        with mock.patch("feclora.deployment.service.threading.Thread", BrokenThread):
            with self.assertRaisesRegex(DeploymentServiceError, "cannot start deployment worker"):
                service._handle_ipc("arm", {
                    "job_id": service.job.job_id,
                    "confirmation": "ARM " + service.job.job_id,
                })
        self.assertFalse(service._arm_requested)
        self.assertIsNone(service._worker)

    def test_arm_starts_one_worker_after_all_clients_are_ready(self):
        client = SimpleNamespace(mac_address="02:00:00:00:00:01", state=ClientState.READY, detail=None)
        service = make_service(clients=(client,))
        with mock.patch("feclora.deployment.service.threading.Thread", FakeThread):
            result = service._handle_ipc("arm", {
                "job_id": service.job.job_id,
                "confirmation": "ARM " + service.job.job_id,
            })
        self.assertTrue(result["accepted"])
        self.assertTrue(service._arm_requested)
        self.assertEqual(len(FakeThread.instances), 1)
        self.assertTrue(FakeThread.instances[0].started)

    def test_automatic_arm_is_rejected_after_shutdown_begins(self):
        client = SimpleNamespace(mac_address="02:00:00:00:00:01", state=ClientState.READY, detail=None)
        service = make_service(clients=(client,))
        service.job.start_policy = "automatic"
        service._stop_event.set()
        with mock.patch("feclora.deployment.service.threading.Thread", FakeThread):
            self.assertFalse(service._maybe_auto_arm())
        self.assertFalse(service._arm_requested)
        self.assertIsNone(service._worker)
        self.assertEqual(FakeThread.instances, [])

    def test_automatic_worker_start_failure_is_retryable(self):
        client = SimpleNamespace(mac_address="02:00:00:00:00:01", state=ClientState.READY, detail=None)
        service = make_service(clients=(client,))
        service.job.start_policy = "automatic"
        class BrokenThread(FakeThread):
            def start(self):
                raise RuntimeError("thread resources exhausted")
        with mock.patch("feclora.deployment.service.threading.Thread", BrokenThread):
            self.assertFalse(service._maybe_auto_arm())
        self.assertFalse(service._arm_requested)
        self.assertIsNone(service._worker)
        self.assertIn("cannot start automatic", service._last_error)

    def test_multicast_arm_requires_igmp_verification_phrase(self):
        client = SimpleNamespace(mac_address="02:00:00:00:00:01", state=ClientState.READY, detail=None)
        service = make_service(transport="multicast", clients=(client,))
        with mock.patch(
            "feclora.deployment.service.inspect_multicast_interface",
            return_value=SimpleNamespace(route_interface="enp1s0"),
        ) as preflight, mock.patch("feclora.deployment.service.threading.Thread", FakeThread):
            result = service._handle_ipc("arm", {
                "job_id": service.job.job_id,
                "confirmation": "ARM MULTICAST " + service.job.job_id + " IGMP-VERIFIED",
            })
        self.assertTrue(result["accepted"])
        preflight.assert_called_once_with("enp1s0", "239.10.10.10", role="sender")

    def test_multicast_requires_distinct_typed_confirmation(self):
        client = SimpleNamespace(mac_address="02:00:00:00:00:01", state=ClientState.READY, detail=None)
        service = make_service(transport="multicast", clients=(client,))
        with self.assertRaisesRegex(DeploymentServiceError, "exact job-specific"):
            service._handle_ipc("arm", {
                "job_id": service.job.job_id,
                "confirmation": "ARM " + service.job.job_id,
            })

    def test_arm_is_rejected_after_shutdown_begins(self):
        client = SimpleNamespace(mac_address="02:00:00:00:00:01", state=ClientState.READY, detail=None)
        service = make_service(clients=(client,))
        service._stop_event = threading.Event()
        service._stop_event.set()
        with mock.patch("feclora.deployment.service.threading.Thread", FakeThread):
            with self.assertRaisesRegex(DeploymentServiceError, "shutdown has begun"):
                service._handle_ipc("arm", {
                    "job_id": service.job.job_id,
                    "confirmation": "ARM " + service.job.job_id,
                })
        self.assertEqual(FakeThread.instances, [])

    def test_cancel_is_available_only_before_arm(self):
        service = make_service()
        result = service._handle_ipc("cancel", {
            "job_id": service.job.job_id,
            "confirmation": "CANCEL " + service.job.job_id,
        })
        self.assertTrue(service.control.cancelled)
        self.assertTrue(result["accepted"])
        self.assertEqual(result["job_state"], "cancelled")

    def test_cancel_rejects_running_job(self):
        service = make_service()
        service.coordinator.state = JobState.RUNNING
        with self.assertRaisesRegex(DeploymentServiceError, "only before arming"):
            service._handle_ipc("cancel", {
                "job_id": service.job.job_id,
                "confirmation": "CANCEL " + service.job.job_id,
            })

    def test_service_restart_refuses_running_journal_without_resuming(self):
        from feclora.deployment.job import DeploymentJob
        from feclora.deployment.journal import DeploymentJournal

        job = DeploymentJob.from_dict({
            "schema_version": 1, "job_id": "12345678-1234-4234-8234-123456789abc",
            "operation": "restore", "image_id": "image-1",
            "authorized_clients": ["02:00:00:00:00:01"],
            "network_interface": "enp1s0", "transport": "unicast",
            "multicast_group": None, "multicast_port": None,
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        })
        with tempfile.TemporaryDirectory() as directory:
            journal_path = Path(directory) / f"{job.job_id}.jsonl"
            journal = DeploymentJournal(journal_path, job.job_id)
            journal({
                "timestamp": "2026-11-17T00:00:00+00:00",
                "job_id": job.job_id, "event": "job_created",
                "job_state": "created", "job": job.to_dict(),
            })
            journal({
                "timestamp": "2026-11-17T00:00:01+00:00",
                "job_id": job.job_id, "event": "service_started", "job_state": "created",
            })
            journal({
                "timestamp": "2026-11-17T00:00:02+00:00",
                "job_id": job.job_id, "event": "client_connected",
                "job_state": "created", "client_mac": "02:00:00:00:00:01",
                "client_state": "connected",
            })
            journal({
                "timestamp": "2026-11-17T00:00:03+00:00",
                "job_id": job.job_id, "event": "client_ready",
                "job_state": "created", "client_mac": "02:00:00:00:00:01",
                "client_state": "ready",
            })
            journal({
                "timestamp": "2026-11-17T00:00:04+00:00",
                "job_id": job.job_id, "event": "job_armed", "job_state": "armed",
            })
            journal({
                "timestamp": "2026-11-17T00:00:05+00:00",
                "job_id": job.job_id, "event": "job_running", "job_state": "running",
            })
            journal({
                "timestamp": "2026-11-17T00:00:06+00:00",
                "job_id": job.job_id, "event": "client_running",
                "job_state": "running", "client_mac": "02:00:00:00:00:01",
                "client_state": "running",
            })

            with mock.patch(
                "feclora.deployment.service.JOURNAL_DIRECTORY", Path(directory),
            ), mock.patch(
                "feclora.deployment.service.load_server_runtime_config",
                return_value=SimpleNamespace(),
            ):
                with self.assertRaisesRegex(
                    DeploymentServiceError, "inspect and reconcile its journal instead of resuming it",
                ):
                    DeploymentService(job.job_id)

    def test_s3_repository_id_collision_with_filesystem_registry_is_rejected(self):
        from feclora.deployment.service import _assert_repository_id_unambiguous
        with mock.patch("feclora.storage.repository_manager.RemoteRepositoryManager") as manager:
            manager.return_value.contains.return_value = True
            with self.assertRaisesRegex(DeploymentServiceError, "ambiguous.*filesystem and S3"):
                _assert_repository_id_unambiguous("archive")
        manager.return_value.contains.assert_called_once_with("archive")

    def test_s3_client_capture_is_published_inside_transfer_callback(self):
        service = DeploymentService.__new__(DeploymentService)
        service.job = SimpleNamespace(
            operation="save", transport="unicast", image_id="captured-image",
            authorized_clients=("02:00:00:00:00:01",),
        )
        service.repository_path = "/tmp/feclora-s3-stage"
        service.manifest_path = None
        service._s3_object_repository = mock.Mock()
        service._last_error = None
        service._worker_lock = threading.RLock()
        service._arm_requested = True
        service.coordinator = FakeCoordinator(state=JobState.RUNNING)
        class Control:
            def run_one_client_job(self, repository, *, manifest_path=None, saved_image_callback=None):
                self.repository = repository
                self.manifest_path = manifest_path
                self.callback = saved_image_callback
                saved_image_callback("/tmp/feclora-s3-stage/captured-image.manifest.json")
                return {"02:00:00:00:00:01": "succeeded"}
        service.control = Control()
        service._run_job()
        self.assertEqual(service.control.repository, service.repository_path)
        service._s3_object_repository.upload_image_set.assert_called_once_with(
            service.repository_path, "captured-image",
        )
        self.assertIsNotNone(service.control.callback)

    def test_remote_repository_lease_is_held_until_service_shutdown_finishes(self):
        lease_fd = os.open(os.devnull, os.O_RDONLY)
        self.addCleanup(lambda: os.close(lease_fd) if _fd_is_open(lease_fd) else None)
        service = make_service()
        service.job.repository_id = "images"
        service.config = SimpleNamespace(
            bind_address="192.0.2.10", port=9443,
        )
        service._lock_fd = None
        service._pxe_state = None
        service.firewall = SimpleNamespace(on_change=None)
        service._firewall_changed = lambda _state: None
        service._write_firewall_state = lambda _state: None
        service.journal = mock.Mock()
        service._acquire_instance_lock = lambda: None
        service._stop_event = threading.Event()

        class Worker:
            joined = False

            def is_alive(self):
                return True

            def join(self):
                os.fstat(lease_fd)
                self.joined = True

        worker = Worker()
        service._worker = worker

        class IPC:
            def start(self):
                service._stop_event.set()

            def stop(self):
                pass

        service.ipc = IPC()

        class Control:
            def start(self, *_args, **_kwargs):
                pass

            def stop(self):
                os.fstat(lease_fd)
                if not worker.joined:
                    raise AssertionError("control sessions stopped before the active worker finished")

        service.control = Control()
        manager = mock.Mock()
        manager.acquire_usage_lock.return_value = lease_fd
        manager.resolve.return_value = "/mnt/feclora/images"

        with mock.patch(
            "feclora.storage.repository_manager.RemoteRepositoryManager",
            return_value=manager,
        ), mock.patch(
            "feclora.deployment.service.recover_stale_runtime_artifacts",
        ):
            service.run()

        manager.acquire_usage_lock.assert_called_once_with("images")
        manager.resolve.assert_called_once_with("images", write=False)
        self.assertTrue(worker.joined)
        with self.assertRaises(OSError):
            os.fstat(lease_fd)


    def test_remote_repository_disappearing_after_lease_prevents_service_start(self):
        lease_fd = os.open(os.devnull, os.O_RDONLY)
        self.addCleanup(lambda: os.close(lease_fd) if _fd_is_open(lease_fd) else None)
        service = make_service()
        service.job.repository_id = "images"
        service.config = SimpleNamespace(bind_address="192.0.2.10", port=9443)
        service._lock_fd = None
        service._pxe_state = None
        service.firewall = SimpleNamespace(on_change=None)
        service._firewall_changed = lambda _state: None
        service._write_firewall_state = lambda _state: None
        service.journal = mock.Mock()
        service._acquire_instance_lock = lambda: None
        service.ipc = mock.Mock()
        service.control = mock.Mock()
        manager = mock.Mock()
        manager.acquire_usage_lock.return_value = lease_fd
        manager.resolve.side_effect = FileNotFoundError("remote mount disappeared")

        with mock.patch(
            "feclora.storage.repository_manager.RemoteRepositoryManager",
            return_value=manager,
        ), mock.patch(
            "feclora.deployment.service.recover_stale_runtime_artifacts",
        ):
            with self.assertRaisesRegex(
                DeploymentServiceError,
                "cannot be leased and verified for this restore",
            ):
                service.run()

        manager.acquire_usage_lock.assert_called_once_with("images")
        manager.resolve.assert_called_once_with("images", write=False)
        service.control.start.assert_not_called()
        service.ipc.start.assert_not_called()
        service.control.stop.assert_called_once()
        service.ipc.stop.assert_called_once()
        with self.assertRaises(OSError):
            os.fstat(lease_fd)

    def test_stale_private_root_socket_is_removed_after_lock_is_held(self):
        info = SimpleNamespace(
            st_mode=stat.S_IFSOCK | 0o600, st_uid=0, st_dev=12, st_ino=34,
        )
        with mock.patch("feclora.deployment.service.os.lstat", return_value=info), \
             mock.patch("feclora.deployment.service.os.open", return_value=99), \
             mock.patch("feclora.deployment.service.os.fsync"), \
             mock.patch("feclora.deployment.service.os.close"), \
             mock.patch("pathlib.Path.unlink") as unlink:
            recover_stale_ipc_socket(lock_held=True)
        unlink.assert_called_once()

    def test_stale_ipc_recovery_refuses_regular_files(self):
        info = SimpleNamespace(
            st_mode=stat.S_IFREG | 0o600, st_uid=0, st_dev=12, st_ino=34,
        )
        with mock.patch("feclora.deployment.service.os.lstat", return_value=info):
            with self.assertRaisesRegex(DeploymentServiceError, "not a private root-owned Unix socket"):
                recover_stale_ipc_socket(lock_held=True)


class DeploymentServiceLockTests(unittest.TestCase):
    def _exercise_lock(self, acquire, *, link_count, expected_flag):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = os.path.join(directory, "deployment.lock")
            runtime_info = SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o700, st_uid=0,
            )
            lock_info = SimpleNamespace(
                st_mode=stat.S_IFREG | 0o600, st_uid=0, st_nlink=link_count,
            )
            real_open = os.open
            opened = {}

            def tracked_open(path, flags, mode=0o777):
                opened["flags"] = flags
                fd = real_open(path, flags, mode)
                opened["fd"] = fd
                return fd

            with mock.patch("feclora.deployment.service.RUNTIME_DIRECTORY", Path(directory)), \
                 mock.patch("feclora.deployment.service.LOCK_FILE", Path(lock_path)), \
                 mock.patch("feclora.deployment.service.os.lstat", return_value=runtime_info), \
                 mock.patch("feclora.deployment.service.os.open", side_effect=tracked_open), \
                 mock.patch("feclora.deployment.service.os.fstat", return_value=lock_info), \
                 mock.patch("feclora.deployment.service.fcntl.flock"):
                if link_count == 1:
                    fd = acquire()
                    self.assertEqual(fd, opened["fd"])
                    self.assertTrue(opened["flags"] & expected_flag)
                    os.close(fd)
                else:
                    with self.assertRaisesRegex(DeploymentServiceError, "lock file is unsafe"):
                        acquire()
            if link_count != 1:
                with self.assertRaises(OSError):
                    os.fstat(opened["fd"])

    def test_instance_lock_is_close_on_exec_and_rejects_hardlinks(self):
        service = DeploymentService.__new__(DeploymentService)
        service._lock_fd = None
        self._exercise_lock(lambda: (service._acquire_instance_lock(), service._lock_fd)[1], link_count=1,
                            expected_flag=getattr(os, "O_CLOEXEC", 0))
        self._exercise_lock(lambda: (service._acquire_instance_lock(), service._lock_fd)[1], link_count=2,
                            expected_flag=getattr(os, "O_CLOEXEC", 0))

    def test_recovery_lock_is_close_on_exec_and_rejects_hardlinks(self):
        from feclora.deployment.service import _acquire_recovery_lock
        self._exercise_lock(_acquire_recovery_lock, link_count=1,
                            expected_flag=getattr(os, "O_CLOEXEC", 0))
        self._exercise_lock(_acquire_recovery_lock, link_count=2,
                            expected_flag=getattr(os, "O_CLOEXEC", 0))


if __name__ == "__main__":
    unittest.main()
