import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from feclora.deployment.client_service import (
    ClientDeploymentService, ClientJobServiceError, mark_client_job_interrupted,
    _select_multicast_interface, _prepare_client_save_repository,
)


JOB_ID = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
DEVICE = "/dev/sda"
SERVER_IDENTITY = "URI:feclora-server"


class ClientDeploymentServiceTests(unittest.TestCase):
    def _job(self, transport="unicast", target_bindings=None):
        from feclora.deployment.job import DeploymentJob
        payload = {
            "schema_version": 2, "job_id": JOB_ID, "operation": "restore",
            "image_id": "golden-image", "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56"] if transport == "unicast" else ["52:54:00:12:34:56", "52:54:00:12:34:57"],
            "network_interface": "enp1s0", "transport": transport,
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        }
        if target_bindings:
            payload["target_bindings"] = target_bindings
        return DeploymentJob.from_dict(payload)

    def _pxe_unattended_job(self):
        from feclora.deployment.job import DeploymentJob
        return DeploymentJob.from_dict({
            "schema_version": 2, "job_id": JOB_ID, "operation": "restore",
            "image_id": "golden-image", "target_type": "disk",
            "authorized_clients": [], "network_interface": "auto",
            "transport": "unicast", "start_policy": "automatic",
            "repository_id": "primary", "confirm_destructive": True,
            "boot_method": "pxe", "admission_mode": "unattended",
            "max_clients": 12, "max_duration_seconds": 300,
            "source_size_bytes": 1000, "logical_sector_size": 512,
        })


    def _pxe_interactive_job(self):
        from feclora.deployment.job import DeploymentJob
        return DeploymentJob.from_dict({
            "schema_version": 2, "job_id": JOB_ID, "operation": "restore",
            "image_id": "golden-image", "target_type": "disk",
            "authorized_clients": [], "network_interface": "auto",
            "transport": "unicast", "start_policy": "manual",
            "repository_id": "primary", "confirm_destructive": True,
            "boot_method": "pxe", "admission_mode": "interactive",
            "max_clients": 4, "max_duration_seconds": 120,
            "source_size_bytes": None, "logical_sector_size": None,
        })

    def test_client_save_mounts_and_leases_its_own_webdav_repository(self):
        job = SimpleNamespace(repository_id="dav-images", image_id="golden")
        lock_fd = os.open(os.devnull, os.O_RDONLY)
        remote = mock.Mock()
        remote.list.return_value = [{"id": "dav-images"}]
        remote.resolve.side_effect = [RuntimeError("not mounted"), "/run/feclora/repositories/dav"]
        remote.acquire_usage_lock.return_value = lock_fd
        s3 = mock.Mock()
        s3.list.return_value = []
        with mock.patch("feclora.storage.repository_manager.RemoteRepositoryManager", return_value=remote), \
             mock.patch("feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=s3):
            path, acquired, temporary, callback = _prepare_client_save_repository(job)
        self.assertEqual(path, "/run/feclora/repositories/dav")
        self.assertEqual(acquired, lock_fd)
        self.assertIsNone(temporary)
        self.assertIsNone(callback)
        remote.mount.assert_called_once_with("dav-images")
        remote.resolve.assert_called_with("dav-images", write=True)
        os.close(acquired)

    def test_client_s3_save_stages_privately_and_uploads_directly(self):
        job = SimpleNamespace(repository_id="s3-images", image_id="golden")
        lock_fd = os.open(os.devnull, os.O_RDONLY)
        remote = mock.Mock()
        remote.list.return_value = []
        s3_repository = mock.Mock()
        s3 = mock.Mock()
        s3.list.return_value = [{"id": "s3-images", "read_only": False}]
        s3.acquire_usage_lock.return_value = lock_fd
        s3.repository.return_value = s3_repository
        with mock.patch("feclora.storage.repository_manager.RemoteRepositoryManager", return_value=remote), \
             mock.patch("feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=s3):
            path, acquired, temporary, callback = _prepare_client_save_repository(job)
        self.assertTrue(path.startswith(tempfile.gettempdir()))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o700)
        callback(os.path.join(path, "golden.manifest.json"))
        s3_repository.upload_image_set.assert_called_once_with(path, "golden")
        temporary.cleanup()
        os.close(acquired)

    def test_client_s3_save_releases_repository_lease_when_staging_creation_fails(self):
        job = SimpleNamespace(repository_id="s3-images", image_id="golden")
        lock_fd = os.open(os.devnull, os.O_RDONLY)
        remote = mock.Mock()
        remote.list.return_value = []
        s3 = mock.Mock()
        s3.list.return_value = [{"id": "s3-images", "read_only": False}]
        s3.acquire_usage_lock.return_value = lock_fd
        with mock.patch("feclora.storage.repository_manager.RemoteRepositoryManager", return_value=remote), \\
             mock.patch("feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=s3), \\
             mock.patch("feclora.deployment.client_service.tempfile.TemporaryDirectory", side_effect=OSError("no space")):
            with self.assertRaisesRegex(OSError, "no space"):
                _prepare_client_save_repository(job)
        with self.assertRaises(OSError):
            os.fstat(lock_fd)

    def test_unattended_pxe_selects_the_only_compatible_internal_disk(self):
        job = self._pxe_unattended_job()
        internal = {
            "type": "disk", "path": "/dev/nvme0n1", "size_bytes": 2000,
            "logical_sector_size": 512, "transport": "nvme",
            "removable": False, "hotplug": False,
            "wwn": "disk-wwn", "serial": "disk-serial",
        }
        usb = {**internal, "path": "/dev/sda", "transport": "usb", "wwn": "usb-wwn"}
        with mock.patch("feclora.deployment.client_service.collect_inventory", return_value={"devices": [internal, usb]}):
            selected = ClientDeploymentService._find_unattended_disk(job, "52:54:00:12:34:99")
        self.assertEqual(selected["path"], "/dev/nvme0n1")

    def test_unattended_pxe_rejects_zero_or_multiple_compatible_internal_disks(self):
        job = self._pxe_unattended_job()
        first = {
            "type": "disk", "path": "/dev/nvme0n1", "size_bytes": 2000,
            "logical_sector_size": 512, "transport": "nvme",
            "removable": False, "hotplug": False, "wwn": "disk-wwn",
        }
        second = {**first, "path": "/dev/sda", "transport": "sata", "wwn": "disk-2"}
        with mock.patch("feclora.deployment.client_service.collect_inventory", return_value={"devices": []}):
            with self.assertRaisesRegex(ClientJobServiceError, "found 0"):
                ClientDeploymentService._find_unattended_disk(job, "52:54:00:12:34:99")
        with mock.patch("feclora.deployment.client_service.collect_inventory", return_value={"devices": [first, second]}):
            with self.assertRaisesRegex(ClientJobServiceError, "found 2"):
                ClientDeploymentService._find_unattended_disk(job, "52:54:00:12:34:99")

    def test_unattended_partition_binding_resolves_partuuid_under_bound_parent(self):
        from feclora.deployment.job import DeploymentJob
        job = DeploymentJob.from_dict({
            "schema_version": 2, "job_id": JOB_ID, "operation": "restore",
            "image_id": "partition-image", "target_type": "partition",
            "authorized_clients": ["52:54:00:12:34:56"],
            "target_bindings": {"52:54:00:12:34:56": {
                "wwn": "parent-wwn", "serial": None, "partuuid": "partition-guid",
            }},
            "network_interface": "enp1s0", "transport": "unicast",
            "start_policy": "automatic", "repository_id": "primary",
            "confirm_destructive": True,
        })
        inventory = {"devices": [{
            "type": "disk", "path": "/dev/sda", "wwn": "parent-wwn",
            "serial": "parent-serial", "major_minor": "8:0",
            "children": [
                {"type": "part", "path": "/dev/sda1", "partuuid": "other-guid"},
                {"type": "part", "path": "/dev/sda2", "partuuid": "partition-guid"},
            ],
        }]}
        with mock.patch("feclora.deployment.client_service.collect_inventory", return_value=inventory):
            selected = ClientDeploymentService._find_unattended_disk(job, "52:54:00:12:34:56")
        self.assertEqual(selected["path"], "/dev/sda2")
        self.assertEqual(selected["parent_path"], "/dev/sda")
        self.assertEqual(selected["wwn"], "parent-wwn")
        self.assertTrue(job.authorizes_target("52:54:00:12:34:56", selected))

    def test_unattended_partition_binding_rejects_duplicate_partuuid(self):
        from feclora.deployment.job import DeploymentJob
        job = DeploymentJob.from_dict({
            "schema_version": 2, "job_id": JOB_ID, "operation": "restore",
            "image_id": "partition-image", "target_type": "partition",
            "authorized_clients": ["52:54:00:12:34:56"],
            "target_bindings": {"52:54:00:12:34:56": {
                "wwn": "parent-wwn", "serial": None, "partuuid": "duplicate-guid",
            }},
            "network_interface": "enp1s0", "transport": "unicast",
            "start_policy": "automatic", "repository_id": "primary",
            "confirm_destructive": True,
        })
        inventory = {"devices": [{
            "type": "disk", "path": "/dev/sda", "wwn": "parent-wwn",
            "children": [
                {"type": "part", "path": "/dev/sda1", "partuuid": "duplicate-guid"},
                {"type": "part", "path": "/dev/sda2", "partuuid": "duplicate-guid"},
            ],
        }]}
        with mock.patch("feclora.deployment.client_service.collect_inventory", return_value=inventory):
            with self.assertRaisesRegex(ClientJobServiceError, "exactly one existing partition"):
                ClientDeploymentService._find_unattended_disk(job, "52:54:00:12:34:56")

    def test_find_device_resolves_only_unique_healthy_linear_or_thin_lv(self):
        inventory = {
            "devices": [{"type": "lvm", "path": "/dev/dm-2", "major_minor": "253:2", "size_bytes": 8 * 1024**3}],
            "volume_topology": {"status": "available", "volume_groups": [{
                "name": "vg0", "status": "healthy", "logical_volumes": [{
                    "name": "data", "path": "/dev/vg0/data", "major_minor": "253:2",
                    "segment_type": "linear", "size_bytes": 8 * 1024**3,
                    "health": None, "snapshot": False, "hidden": False,
                }],
            }]},
        }
        with mock.patch("feclora.deployment.client_service.collect_inventory", return_value=inventory):
            selected = ClientDeploymentService._find_device("/dev/vg0/data", "logical_volume")
        self.assertEqual(selected["path"], "/dev/vg0/data")
        self.assertEqual(selected["major_minor"], "253:2")
        self.assertEqual(selected["type"], "lvm")

    def test_find_device_rejects_unsupported_lv_layout(self):
        inventory = {
            "devices": [{"type": "lvm", "path": "/dev/dm-2", "major_minor": "253:2"}],
            "volume_topology": {"status": "available", "volume_groups": [{
                "name": "vg0", "status": "healthy", "logical_volumes": [{
                    "name": "data", "path": "/dev/vg0/data", "major_minor": "253:2",
                    "segment_type": "raid1", "health": None, "snapshot": False, "hidden": False,
                }],
            }]},
        }
        with mock.patch("feclora.deployment.client_service.collect_inventory", return_value=inventory):
            with self.assertRaisesRegex(ClientJobServiceError, "not uniquely present"):
                ClientDeploymentService._find_device("/dev/vg0/data", "logical_volume")

    def test_client_service_runs_only_after_server_start_and_persists_terminal_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request = root / (JOB_ID + ".request.json")
            request.write_text(json.dumps({
                "schema_version": 1, "job_id": JOB_ID, "host": "192.0.2.10",
                "device_path": DEVICE, "compression": "gzip", "network_interface": "enp1s0" ,
                "confirmation": f"ERASE {DEVICE}",
            }), encoding="utf-8")
            request.chmod(0o600)
            service = ClientDeploymentService(JOB_ID)
            service.request_path = request
            service.status_path = root / (JOB_ID + ".status.json")
            service.lock_path = root / (JOB_ID + ".lock")
            config = SimpleNamespace(
                host="192.0.2.10", port=9443,
                mac_address="52:54:00:12:34:56",
                repository="/var/lib/feclora/images",
            )
            block_info = SimpleNamespace(st_mode=stat.S_IFBLK | 0o600)
            real_stat = os.stat

            join_options = {}
            def fake_join(host, port, **kwargs):
                join_options.update(kwargs)
                join_options["port"] = port
                job = self._job(target_bindings={
                    "52:54:00:12:34:56": {"wwn": "wwn-test-1", "serial": "SN-1"},
                })
                approval = kwargs["prepare_local_target"](job)
                success, detail = kwargs["execute_job"](job, object(), approval)
                return job, success, detail

            with mock.patch.object(service, "_acquire_lock"), \
                 mock.patch("feclora.deployment.service.recover_stale_runtime_artifacts"), \
                 mock.patch("feclora.deployment.client_service.CLIENT_JOB_DIRECTORY", root), \
                 mock.patch("feclora.deployment.client_service._ensure_directory"), \
                 mock.patch("feclora.deployment.client_service._write_private_json",
                            side_effect=lambda path, value: Path(path).write_text(json.dumps(value), encoding="utf-8")), \
                 mock.patch("feclora.deployment.client_service._read_private_json", return_value={
                     "schema_version": 1, "job_id": JOB_ID, "host": "192.0.2.10",
                     "device_path": DEVICE, "compression": "gzip", "network_interface": "enp1s0",
                     "confirmation": f"ERASE {DEVICE}",
                 }), \
                 mock.patch("feclora.deployment.client_service.load_client_runtime_config", return_value=config), \
                 mock.patch.object(ClientDeploymentService, "_find_device", return_value={
                     "model": "Test disk", "size_bytes": 1024,
                    "serial": "SN-1", "wwn": "wwn-test-1",
                 }), \
                 mock.patch("feclora.deployment.client_service.check_capture_source_safe"), \
                 mock.patch("feclora.network.interface_discovery.discover_interface_addresses", return_value=[SimpleNamespace(address="192.0.2.20")]), \
                 mock.patch("feclora.deployment.client_service.os.stat",
                            side_effect=lambda path, *args, **kwargs: block_info if os.fspath(path) == DEVICE else real_stat(path, *args, **kwargs)), \
                 mock.patch("feclora.deployment.client_service.join_deployment", side_effect=fake_join), \
                 mock.patch("feclora.deployment.client_service.execute_client_image_job",
                            return_value=(True, "image restored and verified")) as execute:
                service.run()

            status = json.loads(service.status_path.read_text(encoding="utf-8"))
            self.assertEqual(status["phase"], "completed", status)
            self.assertTrue(status["success"])
            self.assertEqual(status["target_description"], "Test disk 1024 SN-1")
            self.assertFalse(request.exists())
            execute.assert_called_once()
            self.assertEqual(join_options["source_address"], "192.0.2.20")
            self.assertEqual(join_options["network_interface"], "enp1s0")
            self.assertEqual(join_options["port"], 9443)


    def test_interactive_pxe_client_uses_real_control_socket_and_reports_ready_after_approval(self):
        import threading
        import time
        from feclora.deployment.control import DeploymentControlServer
        from feclora.deployment.coordinator import DeploymentCoordinator, ClientState, JobState

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "client-cache"
            request_path = root / (JOB_ID + ".request.json")
            job = self._pxe_interactive_job()
            coordinator = DeploymentCoordinator(job)
            coordinator.set_admitted_client_count(1)
            coordinator.close_admission()
            server = DeploymentControlServer(
                coordinator,
                pxe_admission_check=lambda mac: mac == "52:54:00:12:34:56",
            )
            host, port = server.start("127.0.0.1", 0)
            request = {
                "schema_version": 1, "job_id": JOB_ID, "host": host,
                "port": port, "device_path": DEVICE,
                "confirmation": f"ERASE {DEVICE}", "compression": "none",
                "network_interface": "lo", "source_address": "127.0.0.1",
                "image_encrypt": False, "pxe_interactive": True,
                "client_mac": "52:54:00:12:34:56",
            }
            request_path.write_text(json.dumps(request), encoding="utf-8")
            request_path.chmod(0o600)
            service = ClientDeploymentService(JOB_ID)
            service.request_path = request_path
            service.status_path = root / (JOB_ID + ".status.json")
            service.lock_path = root / (JOB_ID + ".lock")
            real_path = Path
            real_lstat = os.lstat
            real_stat = os.stat
            block_info = SimpleNamespace(st_mode=stat.S_IFBLK | 0o600)
            service_errors = []

            def resolve_path(value):
                return cache if os.fspath(value) == "/var/lib/feclora/client-cache" else real_path(value)

            def fake_lstat(path):
                if os.fspath(path) == str(cache):
                    return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)
                return real_lstat(path)

            def run_service():
                try:
                    service.run()
                except Exception as exc:
                    service_errors.append(exc)

            worker = threading.Thread(target=run_service, daemon=True)
            try:
                with mock.patch.object(service, "_acquire_lock"), \
                     mock.patch("feclora.deployment.service.recover_stale_runtime_artifacts"), \
                     mock.patch("feclora.deployment.client_service.CLIENT_JOB_DIRECTORY", root), \
                     mock.patch("feclora.deployment.client_service._ensure_directory"), \
                     mock.patch("feclora.deployment.client_service.Path", side_effect=resolve_path), \
                     mock.patch("feclora.deployment.client_service._read_private_json", return_value=request), \
                     mock.patch("feclora.deployment.client_service._write_private_json", side_effect=lambda path, value: real_path(path).write_text(json.dumps(value), encoding="utf-8")), \
                     mock.patch("feclora.deployment.client_service.load_client_runtime_config", side_effect=AssertionError("PXE must use the boot handoff identity")), \
                     mock.patch("feclora.deployment.client_service.os.lstat", side_effect=fake_lstat), \
                     mock.patch.object(ClientDeploymentService, "_find_device", return_value={
                         "type": "disk", "path": DEVICE, "model": "PXE target", "size_bytes": 1024,
                     }), \
                     mock.patch("feclora.deployment.client_service.check_capture_source_safe"), \
                     mock.patch("feclora.network.interface_discovery.discover_interface_addresses", return_value=[SimpleNamespace(address="127.0.0.1")]), \
                     mock.patch("feclora.network.connection.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="127.0.0.1 dev lo src 127.0.0.1")), \
                     mock.patch("feclora.deployment.client_service.os.stat", side_effect=lambda path, *args, **kwargs: block_info if os.fspath(path) == DEVICE else real_stat(path, *args, **kwargs)), \
                     mock.patch("feclora.deployment.client_service.execute_client_image_job", return_value=(True, "restore completed")):
                    worker.start()
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        records = coordinator.clients()
                        if records and records[0].state is ClientState.READY:
                            break
                        if service.status_path.exists():
                            status = json.loads(service.status_path.read_text(encoding="utf-8"))
                            if status.get("phase") in {"failed", "cancelled"}:
                                self.fail(status.get("detail", "Client service failed before READY"))
                        time.sleep(0.01)
                    self.assertEqual(coordinator.clients()[0].state, ClientState.READY)
                    self.assertEqual(coordinator.state, JobState.CREATED)
                    self.assertEqual(server.arm_and_start(), ("52:54:00:12:34:56",))
                    self.assertEqual(server.collect_results(), {"52:54:00:12:34:56": "succeeded"})
                    worker.join(5)
                    self.assertFalse(worker.is_alive(), "Client service did not finish after START")
                    self.assertEqual(service_errors, [])
                    self.assertEqual(json.loads(service.status_path.read_text(encoding="utf-8"))["phase"], "completed")
                    self.assertFalse(request_path.exists())
            finally:
                server.stop()
                if worker.is_alive():
                    worker.join(5)

    def test_unattended_shared_answer_request_resolves_bound_disk_and_uses_handoff_port(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request_path = root / (JOB_ID + ".request.json")
            request_path.write_text("{}", encoding="utf-8")
            request_path.chmod(0o600)
            service = ClientDeploymentService(JOB_ID)
            service.request_path = request_path
            service.status_path = root / (JOB_ID + ".status.json")
            service.lock_path = root / (JOB_ID + ".lock")
            request = {
                "schema_version": 1, "job_id": JOB_ID, "host": "192.0.2.10",
                "port": 9555, "device_path": None, "confirmation": None,
                "compression": "none", "network_interface": None,
                "image_sign": False, "unattended": True,
            }
            config = SimpleNamespace(
                host="192.0.2.10", port=9443,
                mac_address="52:54:00:12:34:56",
                repository="/var/lib/feclora/images",
            )
            selected = {
                "type": "disk", "path": DEVICE, "wwn": "wwn-01",
                "serial": "serial-01", "model": "Test disk", "size_bytes": 1024,
            }
            job = self._job(target_bindings={
                "52:54:00:12:34:56": {"wwn": "wwn-01", "serial": "serial-01"},
            })
            block_info = SimpleNamespace(st_mode=stat.S_IFBLK | 0o600)
            real_stat = os.stat

            def fake_execute_client_image_job(*args, **kwargs):
                self.assertTrue(callable(kwargs["pre_write_callback"]))
                kwargs["pre_write_callback"]()
                return True, "restore completed"

            def fake_join(host, port, **kwargs):
                approval = kwargs["prepare_local_target"](job)
                self.assertEqual(approval.device_path, DEVICE)
                self.assertEqual(approval.confirmation, f"ERASE {DEVICE}")
                success, detail = kwargs["execute_job"](job, object(), approval)
                return job, success, detail

            with mock.patch.object(service, "_acquire_lock"), \
                 mock.patch("feclora.deployment.service.recover_stale_runtime_artifacts"), \
                 mock.patch("feclora.deployment.client_service.CLIENT_JOB_DIRECTORY", root), \
                 mock.patch("feclora.deployment.client_service._ensure_directory"), \
                 mock.patch("feclora.deployment.client_service._read_private_json", return_value=request), \
                 mock.patch("feclora.deployment.client_service._write_private_json", side_effect=lambda path, value: Path(path).write_text(json.dumps(value), encoding="utf-8")), \
                 mock.patch("feclora.deployment.client_service.load_client_runtime_config", return_value=config), \
                 mock.patch.object(ClientDeploymentService, "_find_device", return_value=selected), \
                 mock.patch("feclora.deployment.client_service.check_capture_source_safe"), \
                 mock.patch("feclora.deployment.client_service.os.stat", side_effect=lambda path, *args, **kwargs: block_info if os.fspath(path) == DEVICE else real_stat(path, *args, **kwargs)), \
                 mock.patch("feclora.deployment.client_service.execute_client_image_job", side_effect=fake_execute_client_image_job), \
                 mock.patch("feclora.deployment.client_service.join_deployment", side_effect=fake_join) as join, \
                 mock.patch.object(ClientDeploymentService, "_find_unattended_disk", return_value=selected) as resolve_target:
                service.run()

            join.assert_called_once()
            self.assertEqual(resolve_target.call_count, 2)
            self.assertEqual(join.call_args.args[0], "192.0.2.10")
            self.assertEqual(join.call_args.args[1], 9555)
            self.assertFalse(join.call_args.kwargs["image_encrypt"])
            status = json.loads(service.status_path.read_text(encoding="utf-8"))
            self.assertEqual(status["phase"], "completed")
            self.assertTrue(status["success"])



    def test_orderly_signal_does_not_interrupt_active_block_device_io(self):
        service = ClientDeploymentService(JOB_ID)
        service._phase = "running"
        service._handle_signal(15, None)
        service._phase = "ready"
        with self.assertRaises(SystemExit):
            service._handle_signal(15, None)

    def test_client_services_share_one_host_wide_execution_lock(self):
        from feclora.deployment.client_service import _job_paths
        other = "d47ac10b-58cc-4372-a567-0e02b2c3d480"
        self.assertEqual(_job_paths(JOB_ID)[2], _job_paths(other)[2])

    def test_job_paths_reject_noncanonical_uuid(self):
        from feclora.deployment.client_service import ClientJobServiceError, _job_paths
        with self.assertRaisesRegex(ClientJobServiceError, "canonical UUID"):
            _job_paths("../unsafe")

    def test_process_exit_marks_nonterminal_client_job_interrupted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status_path = root / f"{JOB_ID}.status.json"
            status_path.write_text(json.dumps({
                "schema_version": 1, "job_id": JOB_ID,
                "phase": "running", "success": None,
                "detail": "restoring", "progress": {"completed_bytes": 4096},
            }), encoding="utf-8")
            status_path.chmod(0o600)
            info = os.stat(status_path, follow_symlinks=False)
            root_owned_info = SimpleNamespace(
                st_mode=info.st_mode, st_uid=0, st_size=info.st_size,
                st_dev=info.st_dev, st_ino=info.st_ino, st_nlink=info.st_nlink,
            )
            def fake_lstat(candidate):
                if Path(candidate) == status_path:
                    return root_owned_info
                raise FileNotFoundError(candidate)

            with mock.patch("feclora.deployment.client_service.CLIENT_JOB_DIRECTORY", root):
                with mock.patch("feclora.deployment.client_service._ensure_directory"):
                    with mock.patch("feclora.deployment.client_service.os.lstat", side_effect=fake_lstat):
                        with mock.patch("feclora.deployment.client_service.os.fstat", return_value=root_owned_info):
                            mark_client_job_interrupted(JOB_ID)
            status = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual(status["phase"], "interrupted")
            self.assertFalse(status["success"])
            self.assertIn("No automatic reconnect or storage resume", status["detail"])
            self.assertEqual(status["progress"], {"completed_bytes": 4096})

    def test_process_exit_rejects_status_for_another_job(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status_path = root / f"{JOB_ID}.status.json"
            status_path.write_text(json.dumps({
                "schema_version": 2,
                "job_id": "f47ac10b-58cc-4372-a567-0e02b2c3d480",
                "phase": "running", "success": None, "detail": "restoring",
            }), encoding="utf-8")
            status_path.chmod(0o600)
            info = os.stat(status_path, follow_symlinks=False)
            root_owned_info = SimpleNamespace(
                st_mode=info.st_mode, st_uid=0, st_size=info.st_size,
                st_dev=info.st_dev, st_ino=info.st_ino, st_nlink=info.st_nlink,
            )

            def fake_lstat(candidate):
                if Path(candidate) == status_path:
                    return root_owned_info
                raise FileNotFoundError(candidate)

            with mock.patch("feclora.deployment.client_service.CLIENT_JOB_DIRECTORY", root):
                with mock.patch("feclora.deployment.client_service._ensure_directory"):
                    with mock.patch("feclora.deployment.client_service.os.lstat", side_effect=fake_lstat):
                        with mock.patch("feclora.deployment.client_service.os.fstat", return_value=root_owned_info):
                            with self.assertRaisesRegex(ClientJobServiceError, "identity or schema"):
                                mark_client_job_interrupted(JOB_ID)
            self.assertEqual(
                json.loads(status_path.read_text(encoding="utf-8"))["phase"],
                "running",
            )

    def test_process_exit_preserves_terminal_client_job_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status_path = root / f"{JOB_ID}.status.json"
            original = {
                "schema_version": 1, "job_id": JOB_ID,
                "phase": "completed", "success": True,
                "detail": "verified", "progress": {"completed_bytes": 8192},
            }
            status_path.write_text(json.dumps(original), encoding="utf-8")
            status_path.chmod(0o600)
            info = os.stat(status_path, follow_symlinks=False)
            root_owned_info = SimpleNamespace(
                st_mode=info.st_mode, st_uid=0, st_size=info.st_size,
                st_dev=info.st_dev, st_ino=info.st_ino, st_nlink=info.st_nlink,
            )
            def fake_lstat(candidate):
                if Path(candidate) == status_path:
                    return root_owned_info
                raise FileNotFoundError(candidate)

            with mock.patch("feclora.deployment.client_service.CLIENT_JOB_DIRECTORY", root):
                with mock.patch("feclora.deployment.client_service._ensure_directory"):
                    with mock.patch("feclora.deployment.client_service.os.lstat", side_effect=fake_lstat):
                        with mock.patch("feclora.deployment.client_service.os.fstat", return_value=root_owned_info):
                            mark_client_job_interrupted(JOB_ID)
            self.assertEqual(json.loads(status_path.read_text(encoding="utf-8")), original)

    def test_process_exit_marks_request_interrupted_if_service_never_wrote_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request_path = root / f"{JOB_ID}.request.json"
            request_path.write_text(json.dumps({"schema_version": 1, "job_id": JOB_ID}), encoding="utf-8")
            request_path.chmod(0o600)
            info = os.stat(request_path, follow_symlinks=False)
            root_owned_info = SimpleNamespace(
                st_mode=info.st_mode, st_uid=0, st_size=info.st_size,
                st_dev=info.st_dev, st_ino=info.st_ino, st_nlink=info.st_nlink,
            )

            def fake_lstat(candidate):
                if Path(candidate) == request_path:
                    return root_owned_info
                raise FileNotFoundError(candidate)

            with mock.patch("feclora.deployment.client_service.CLIENT_JOB_DIRECTORY", root):
                with mock.patch("feclora.deployment.client_service._ensure_directory"):
                    with mock.patch("feclora.deployment.client_service.os.lstat", side_effect=fake_lstat):
                        with mock.patch("feclora.deployment.client_service.os.fstat", return_value=root_owned_info):
                            mark_client_job_interrupted(JOB_ID)
            status_path = root / f"{JOB_ID}.status.json"
            status = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual(status["phase"], "interrupted")
            self.assertFalse(status["success"])
            self.assertIn("before its initial status", status["detail"])
            self.assertFalse(request_path.exists())

    def test_process_exit_removes_request_left_after_initial_status_was_written(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request_path = root / f"{JOB_ID}.request.json"
            status_path = root / f"{JOB_ID}.status.json"
            request_path.write_text(json.dumps({"schema_version": 1, "job_id": JOB_ID}), encoding="utf-8")
            request_path.chmod(0o600)
            status_path.write_text(json.dumps({
                "schema_version": 1, "job_id": JOB_ID,
                "phase": "connecting", "success": None, "detail": "connecting",
            }), encoding="utf-8")
            status_path.chmod(0o600)
            real_lstat = os.lstat
            real_fstat = os.fstat

            def root_owned(info):
                return SimpleNamespace(
                    st_mode=info.st_mode, st_uid=0, st_size=info.st_size,
                    st_dev=info.st_dev, st_ino=info.st_ino, st_nlink=info.st_nlink,
                )

            def fake_lstat(candidate):
                return root_owned(real_lstat(candidate))

            def fake_fstat(fd):
                return root_owned(real_fstat(fd))

            with mock.patch("feclora.deployment.client_service.CLIENT_JOB_DIRECTORY", root):
                with mock.patch("feclora.deployment.client_service._ensure_directory"):
                    with mock.patch("feclora.deployment.client_service.os.lstat", side_effect=fake_lstat):
                        with mock.patch("feclora.deployment.client_service.os.fstat", side_effect=fake_fstat):
                            mark_client_job_interrupted(JOB_ID)
            status = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual(status["phase"], "interrupted")
            self.assertFalse(status["success"])
            self.assertFalse(request_path.exists())

    def test_process_exit_without_client_status_is_a_noop(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with mock.patch("feclora.deployment.client_service.CLIENT_JOB_DIRECTORY", root), \
                 mock.patch("feclora.deployment.client_service._ensure_directory"):
                mark_client_job_interrupted(JOB_ID)
            self.assertEqual(list(root.iterdir()), [])


    def test_multicast_receive_interface_is_selected_and_preflighted(self):
        route = SimpleNamespace(
            returncode=0,
            stdout="239.192.12.20 dev enp2s0 src 192.0.2.10 cache",
        )
        link = SimpleNamespace(interface="enp2s0", up=True, multicast=True)
        with (
            mock.patch("feclora.deployment.client_service.subprocess.run", return_value=route) as run,
            mock.patch("feclora.network.interface_discovery.discover_interface_links", return_value=[link]),
            mock.patch("feclora.network.interface_discovery.discover_interface_addresses", return_value=[SimpleNamespace(address="192.0.2.10")]) as addresses,
        ):
            self.assertEqual(_select_multicast_interface("239.192.12.20"), "enp2s0")
        self.assertEqual(run.call_args.args[0], ["ip", "-o", "route", "get", "239.192.12.20"])
        addresses.assert_called_once_with("enp2s0")

    def test_multicast_receive_interface_rejects_link_without_multicast(self):
        route = SimpleNamespace(
            returncode=0,
            stdout="239.192.12.20 dev enp2s0 src 192.0.2.10 cache",
        )
        link = SimpleNamespace(interface="enp2s0", up=True, multicast=False)
        with (
            mock.patch("feclora.deployment.client_service.subprocess.run", return_value=route),
            mock.patch("feclora.network.interface_discovery.discover_interface_links", return_value=[link]),
            self.assertRaisesRegex(ClientJobServiceError, "without multicast support"),
        ):
            _select_multicast_interface("239.192.12.20")

    def test_multicast_receive_interface_rejects_link_that_is_down(self):
        route = SimpleNamespace(
            returncode=0,
            stdout="239.192.12.20 dev enp2s0 src 192.0.2.10 cache",
        )
        link = SimpleNamespace(interface="enp2s0", up=False, multicast=True)
        with (
            mock.patch("feclora.deployment.client_service.subprocess.run", return_value=route),
            mock.patch("feclora.network.interface_discovery.discover_interface_links", return_value=[link]),
            self.assertRaisesRegex(ClientJobServiceError, "not UP"),
        ):
            _select_multicast_interface("239.192.12.20")


if __name__ == "__main__":
    unittest.main()
