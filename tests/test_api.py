import hashlib
from contextlib import nullcontext
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from feclora.api import APIError, dispatch, main, _device, _find_inventory_device, _certificate_status, _renew_server_certificate
from feclora.deployment.job import DeploymentJob


class PXEOperationHistoryTests(unittest.TestCase):
    def test_pxe_restore_result_is_reconciled_into_local_history_and_not_cancellable(self):
        import json
        import stat
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from feclora.api import _local_operations

        operation_id = "8a6d1b3c-1e8e-4d4c-9a50-0f12e4a3b456"
        events = [
            {
                "operation_id": operation_id, "operation": "restore_disk",
                "target": "/dev/sda", "image_id": "pxe-golden",
                "pid": 1, "boot_id": "previous-boot", "process_start_ticks": 10,
                "timestamp": "2026-11-13T00:00:00Z", "status": "interrupted",
                "recovery_note": "originating process exited",
            },
            {
                "operation_id": operation_id, "operation": "restore_disk",
                "target": "/dev/sda", "image_id": "pxe-golden",
                "pid": 1, "boot_id": "previous-boot", "process_start_ticks": 10,
                "timestamp": "2026-11-13T00:00:01Z", "status": "progress",
                "bytes_done": 4096, "bytes_total": 8192,
            },
        ]
        class EmptyStore:
            def list_with_errors(self, limit=100):
                return [], []
        with tempfile.TemporaryDirectory() as root:
            journal = Path(root) / "operations.jsonl"
            journal.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
            journal.chmod(0o600)
            fake_stat = SimpleNamespace(
                st_mode=stat.S_IFREG | 0o600, st_uid=0,
                st_size=journal.stat().st_size,
            )
            with patch("feclora.api._PXE_OPERATION_LOG_PATH", journal), \
                 patch("feclora.api._local_operation_store", return_value=EmptyStore()), \
                 patch("feclora.api.os.fstat", return_value=fake_stat), \
                 patch("feclora.api.os.geteuid", return_value=0):
                result = _local_operations({"limit": 10})
        self.assertEqual(len(result["operations"]), 1)
        item = result["operations"][0]
        self.assertEqual(item["action"], "pxe_restore_disk")
        self.assertEqual(item["state"], "interrupted")
        self.assertFalse(item["cancellable"])
        self.assertEqual(item["events"][0]["details"]["target"], "/dev/sda")
        self.assertEqual(item["events"][0]["details"]["reason"], "originating process exited")
        self.assertEqual(item["events"][1]["details"]["bytes_done"], 4096)


class APITests(unittest.TestCase):
    def test_stratis_capture_has_only_one_dispatch_implementation(self):
        source = Path("feclora/api.py").read_text(encoding="utf-8")
        start = source.index("def _execute_operation(")
        end = source.find("\ndef ", start + 1)
        implementation = source[start:end]
        self.assertEqual(
            implementation.count('elif action == "capture_stratis_filesystem":'),
            1,
        )

    def test_api_entrypoint_rejects_overflowing_json_float(self):
        request = '{"action":"status","params":{"value":1e999}}'
        with patch("feclora.api.os.geteuid", return_value=0), \
             patch("feclora.api.sys.argv", ["feclora-api", "status"]), \
             patch("feclora.api.sys.stdin", io.StringIO(request)), \
             patch("feclora.api._emit") as emit:
            self.assertEqual(main(), 1)
        self.assertFalse(emit.call_args.args[0]["ok"])
        self.assertIn("non-finite JSON number", emit.call_args.args[0]["error"])

    def test_api_entrypoint_rejects_non_finite_json_numbers(self):
        request = '{"action":"status","params":{"value":NaN}}'
        with patch("feclora.api.os.geteuid", return_value=0), \
             patch("feclora.api.sys.argv", ["feclora-api", "status"]), \
             patch("feclora.api.sys.stdin", io.StringIO(request)), \
             patch("feclora.api._emit") as emit:
            self.assertEqual(main(), 1)
        self.assertFalse(emit.call_args.args[0]["ok"])
        self.assertIn("non-finite JSON number", emit.call_args.args[0]["error"])

    def test_configure_wayland_keyboard_dispatches_only_allowlisted_session_parameters(self):
        expected = {"requested": True, "restart_requested": True, "persistent": False}
        with patch("feclora.system_preferences.configure_wayland_keyboard", return_value=expected) as configure:
            result = dispatch({
                "action": "configure_wayland_keyboard",
                "params": {"layout": "es", "language": "es"},
            })
        self.assertEqual(result, expected)
        configure.assert_called_once_with({"layout": "es", "language": "es"})

    def test_open_root_terminal_requests_only_the_fixed_local_systemd_unit(self):
        with patch("feclora.api.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")) as runner:
            result = dispatch({"action": "open_root_terminal", "params": {}})
        self.assertEqual(result, {"requested": True})
        args, kwargs = runner.call_args
        self.assertEqual(args[0], ["/usr/bin/systemctl", "start", "--no-block", "feclora-root-terminal.service"])
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(kwargs["check"] is False)

    def test_open_root_terminal_rejects_parameters_and_systemd_errors(self):
        with self.assertRaisesRegex(APIError, "does not accept parameters"):
            dispatch({"action": "open_root_terminal", "params": {"command": "/bin/sh"}})
        with patch("feclora.api.subprocess.run", return_value=SimpleNamespace(returncode=1, stdout="", stderr="denied")):
            with self.assertRaisesRegex(APIError, "systemd rejected"):
                dispatch({"action": "open_root_terminal", "params": {}})

    def test_deployment_bundle_worker_uses_one_validated_shared_answer(self):
        from contextlib import contextmanager
        from feclora.api import _execute_operation

        job = {
            "schema_version": 1, "job_id": "00000000-0000-4000-8000-000000000020",
            "operation": "restore", "image_id": "fleet-image", "target_type": "disk",
            "authorized_clients": ["02:00:00:00:00:01", "02:00:00:00:00:02"],
            "network_interface": "enp2s0", "transport": "multicast",
            "multicast_group": "239.10.10.10", "multicast_port": 9000,
            "start_policy": "automatic", "repository_id": "primary",
            "target_bindings": {
                "02:00:00:00:00:01": {"wwn": "naa.00000001", "serial": "disk-1"},
                "02:00:00:00:00:02": {"wwn": "naa.00000002", "serial": "disk-2"},
            },
            "confirm_destructive": True,
        }
        params = {
            "base_iso_path": "/var/tmp/feclora-live.iso", "image_id": "fleet-image",
            "deployment_job": job, "bundle_name": "fleet-bundle",
            "repository_id": "primary",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "fleet-image.manifest.json"
            manifest.write_text("{}")

            @contextmanager
            def repository_context(*args, **kwargs):
                yield root

            def build(*args):
                answer_path = Path(args[3])
                answer = json.loads(answer_path.read_text())
                self.assertEqual(answer["job_id"], job["job_id"])
                self.assertEqual(answer["target_bindings"], job["target_bindings"])
                return {"published": True, "output_directory": args[4]}

            with patch("feclora.api._operation_repository_context", repository_context), \
                 patch("feclora.api._image_manifest", return_value=manifest), \
                 patch("feclora.storage.s3_repository_manager.S3RepositoryManager.list", return_value=[]), \
                 patch("feclora.storage.deployment_bundle.build_deployment_bundle", side_effect=build), \
                 patch("feclora.api._emit"):
                result = _execute_operation("build_deployment_bundle", params, "bundle-operation")
        self.assertTrue(result["published"])
        self.assertTrue(result["output_directory"].endswith("fleet-bundle"))

    def test_browse_image_passes_verified_partition_selector_to_guestfs(self):
        from contextlib import contextmanager
        from feclora.api import dispatch

        manifest_path = Path("/tmp/feclora-test-image.manifest.json")
        manifest = SimpleNamespace(
            image_id="golden", image_type="disk",
            artifacts=[SimpleNamespace(role="disk-image", encryption="none")],
        )
        layout = {
            "partitions": [
                {"selector": "/dev/sda2"},
                {"selector": "/dev/sda1"},
            ],
        }

        @contextmanager
        def repository_context(*args, **kwargs):
            yield Path("/tmp")

        with patch("feclora.api._operation_repository_context", repository_context), \
             patch("feclora.api._image_manifest", return_value=manifest_path), \
             patch("pathlib.Path.read_text", return_value="{}"), \
             patch("feclora.api.ImageManifest.from_json", return_value=manifest), \
             patch("feclora.api._inspect_image_layout_from_repository", return_value=layout), \
             patch("feclora.api._security_material", return_value={"age_decryption_available": False}), \
             patch("feclora.api._client_runtime_config", return_value=None), \
             patch("feclora.storage.image_browser.browse_image", return_value={"path": "/"}) as browse:
            result = dispatch({
                "action": "browse_image",
                "params": {"image_id": "golden", "partition_index": 1, "path": "/"},
            })

        self.assertEqual(result, {"path": "/"})
        self.assertEqual(browse.call_args.kwargs["expected_partition_selector"], "/dev/sda2")
        self.assertEqual(browse.call_args.kwargs["expected_partition_count"], 2)

    def test_browse_standalone_partition_image_skips_partition_table_inspection(self):
        from contextlib import contextmanager
        from feclora.api import _browse_image

        manifest_path = Path("/tmp/feclora-test-partition.manifest.json")
        manifest = SimpleNamespace(
            image_id="partition", image_type="partition",
            artifacts=[SimpleNamespace(role="partition-image", encryption="none")],
        )
        @contextmanager
        def repository_context(*args, **kwargs):
            yield Path("/tmp")
        with patch("feclora.api._operation_repository_context", repository_context), \
             patch("feclora.api._image_manifest", return_value=manifest_path), \
             patch("pathlib.Path.read_text", return_value="{}"), \
             patch("feclora.api.ImageManifest.from_json", return_value=manifest), \
             patch("feclora.api._inspect_image_layout_from_repository") as inspect, \
             patch("feclora.api._security_material", return_value={"age_decryption_available": False}), \
             patch("feclora.api._client_runtime_config", return_value=None), \
             patch("feclora.storage.image_browser.browse_image", return_value={"path": "/"}) as browse:
            result = _browse_image({"image_id": "partition", "partition_index": 0, "path": "/"})
        inspect.assert_not_called()
        self.assertIsNone(browse.call_args.kwargs["expected_partition_selector"])
        self.assertIsNone(browse.call_args.kwargs["expected_partition_count"])
        self.assertEqual(browse.call_args.args[2], 0)
        self.assertEqual(result, {"path": "/"})

    def test_logical_volume_capture_action_is_submitted_to_durable_worker(self):
        params = {
            "source": "/dev/vg0/data",
            "image_id": "logical-volume",
            "compression": "zstd",
            "encrypt": False,
        }
        with patch("feclora.api._submit_local_operation", return_value={"operation_id": "lv-capture"}) as submit:
            result = dispatch({"action": "capture_logical_volume", "params": params})
        self.assertEqual(result["operation_id"], "lv-capture")
        submit.assert_called_once_with({
            "operation": "capture_logical_volume", "operation_params": params,
        })

    def test_p2v_import_action_is_submitted_to_durable_worker(self):
        params = {
            "source_image_id": "physical-source",
            "image_id": "physical-native",
            "repository_id": "primary",
        }
        with patch("feclora.api._submit_local_operation", return_value={"operation_id": "p2v-import"}) as submit:
            result = dispatch({"action": "import_p2v", "params": params})
        self.assertEqual(result["operation_id"], "p2v-import")
        submit.assert_called_once_with({
            "operation": "import_p2v", "operation_params": params,
        })

    def test_deployment_bundle_action_is_submitted_to_durable_worker(self):
        params = {
            "base_iso_path": "/var/tmp/feclora-live.iso",
            "image_id": "fleet-image",
            "deployment_job": {"schema_version": 1},
            "bundle_name": "fleet-bundle",
            "repository_id": "primary",
        }
        with patch("feclora.api._submit_local_operation", return_value={"operation_id": "bundle-job"}) as submit:
            result = dispatch({"action": "build_deployment_bundle", "params": params})
        self.assertEqual(result["operation_id"], "bundle-job")
        submit.assert_called_once_with({
            "operation": "build_deployment_bundle", "operation_params": params,
        })

    def test_recovery_iso_action_is_submitted_to_durable_worker(self):
        from feclora.api import dispatch
        params = {
            "base_iso_path": "/home/feclora/live.iso", "image_id": "golden",
            "target_wwn": "naa.5000c50012345678", "target_serial": None,
            "confirm_build": "BUILD golden",
        }
        with patch("feclora.api._submit_local_operation", return_value={"operation_id": "job"}) as submit:
            result = dispatch({"action": "build_recovery_iso", "params": params})
        self.assertEqual(result["operation_id"], "job")
        submit.assert_called_once_with({"operation": "build_recovery_iso", "operation_params": params})

    def test_recovery_iso_worker_engine_publishes_only_to_selected_repository(self):
        import tempfile
        from pathlib import Path
        from feclora.api import _execute_operation
        with tempfile.TemporaryDirectory() as root:
            repository = Path(root)
            manifest = repository / "golden.manifest.json"
            manifest.write_text("manifest", encoding="utf-8")
            engine_result = {
                "image_id": "golden", "output_path": str(repository / "golden.recovery.iso"),
                "file_size_bytes": 4096, "payload_size_bytes": 2048,
                "sha256": "a" * 64, "verified": True, "boot_catalog_preserved": True,
            }
            with patch("feclora.storage.recovery_iso.build_recovery_iso", return_value=engine_result) as builder, \
                 patch("feclora.api._operation_repository", return_value=repository), \
                 patch("feclora.api._image_manifest", return_value=manifest):
                result = _execute_operation("build_recovery_iso", {
                    "base_iso_path": "/home/feclora/live.iso", "image_id": "golden",
                    "target_wwn": "naa.5000c50012345678", "target_serial": None,
                    "confirm_build": "BUILD golden",
                }, "operation-id")
            self.assertTrue(result["verified"])
            self.assertTrue(result["boot_catalog_preserved"])
            self.assertEqual(builder.call_args.args[0], "/home/feclora/live.iso")
            self.assertEqual(builder.call_args.args[1], str(repository))
            self.assertEqual(builder.call_args.args[2], str(manifest))
            self.assertEqual(builder.call_args.args[4], str(repository / "golden.recovery.iso"))

    def test_image_manifest_rejects_root_squash_anonymous_ownership(self):
        import stat
        from feclora.api import _image_manifest
        # NFS root_squash commonly maps client-created root files to an
        # anonymous UID. Preserve the root-owned manifest trust boundary.
        with patch("feclora.api.os.lstat", return_value=SimpleNamespace(
            st_mode=stat.S_IFREG | 0o644, st_uid=65534,
        )):
            with self.assertRaisesRegex(APIError, "not a root-owned regular file"):
                _image_manifest("golden", Path("/mnt/nfs/images"))

    def test_rejects_unknown_or_extra_request_fields(self):
        with self.assertRaisesRegex(APIError, "action and optional params"):
            dispatch({"action": "status", "command": "id"})
        with self.assertRaisesRegex(APIError, "unsupported"):
            dispatch({"action": "shell"})

    def test_rejects_parameters_for_read_only_actions(self):
        with self.assertRaisesRegex(APIError, "does not accept parameters"):
            dispatch({"action": "status", "params": {"command": "id"}})

    def test_service_state_reports_the_current_gtk_systemd_unit(self):
        from feclora.api import _service_state

        with patch("feclora.api.subprocess.run", side_effect=[
            SimpleNamespace(returncode=0, stdout="active\n"),
            SimpleNamespace(returncode=0, stdout=""),
            SimpleNamespace(returncode=0, stdout=""),
        ]) as run:
            services = _service_state()

        self.assertEqual(services["GTK interface"], "active")
        self.assertEqual(
            run.call_args_list[0].args[0],
            ["/usr/bin/systemctl", "is-active", "feclora-gtk.service"],
        )

    def test_remote_clone_source_lookup_finds_nested_partition(self):
        inventory = {
            "devices": [{
                "path": "/dev/nvme0n1", "type": "disk", "children": [
                    {"path": "/dev/nvme0n1p1", "type": "part", "read_only": True, "children": []},
                ],
            }],
        }
        matches = _find_inventory_device(inventory, "/dev/nvme0n1p1", "part")
        self.assertEqual(len(matches), 1)
        self.assertTrue(matches[0]["read_only"])

    def test_client_target_binding_helper_builds_partition_binding_from_fresh_inventory(self):
        inventory = {"devices": [{
            "type": "disk", "path": "/dev/sda", "wwn": "naa.parent", "serial": "disk-serial",
            "children": [
                {"type": "part", "path": "/dev/sda1", "partuuid": "partition-guid"},
            ],
        }]}
        config = SimpleNamespace(mac_address="52:54:00:12:34:56")
        with patch("feclora.deployment.runtime_config.load_client_runtime_config", return_value=config), \
             patch("feclora.api.collect_inventory", return_value=inventory):
            result = dispatch({"action": "client_target_binding", "params": {
                "target_type": "partition", "device_path": "/dev/sda1",
            }})
        self.assertEqual(result["binding"], "52:54:00:12:34:56=naa.parent|disk-serial|partition-guid")
        self.assertEqual(result["device_path"], "/dev/sda1")

    def test_client_target_binding_rejects_duplicate_partuuid(self):
        inventory = {"devices": [{
            "type": "disk", "path": "/dev/sda", "wwn": "naa.parent", "children": [
                {"type": "part", "path": "/dev/sda1", "partuuid": "duplicate"},
                {"type": "part", "path": "/dev/sda2", "partuuid": "duplicate"},
            ],
        }]}
        config = SimpleNamespace(mac_address="52:54:00:12:34:56")
        with patch("feclora.deployment.runtime_config.load_client_runtime_config", return_value=config), \
             patch("feclora.api.collect_inventory", return_value=inventory):
            with self.assertRaisesRegex(APIError, "not unique"):
                dispatch({"action": "client_target_binding", "params": {
                    "target_type": "partition", "device_path": "/dev/sda1",
                }})

    def test_client_target_binding_requires_stable_parent_identity(self):
        inventory = {"devices": [{
            "type": "disk", "path": "/dev/sda", "children": [
                {"type": "part", "path": "/dev/sda1", "partuuid": "partition-guid"},
            ],
        }]}
        config = SimpleNamespace(mac_address="52:54:00:12:34:56")
        with patch("feclora.deployment.runtime_config.load_client_runtime_config", return_value=config), \
             patch("feclora.api.collect_inventory", return_value=inventory):
            with self.assertRaisesRegex(APIError, "neither WWN nor serial"):
                dispatch({"action": "client_target_binding", "params": {
                    "target_type": "partition", "device_path": "/dev/sda1",
                }})

    def test_inventory_action_returns_only_inventory(self):
        with patch("feclora.api.collect_inventory", return_value={"devices": []}) as inventory:
            self.assertEqual(dispatch({"action": "inventory"}), {"devices": []})
        inventory.assert_called_once_with()

    def test_images_action_uses_manifest_inventory(self):
        with patch("feclora.api._images", return_value=[{"image_id": "base"}]):
            self.assertEqual(dispatch({"action": "images"}), {"images": [{"image_id": "base"}]})

    def test_logical_volume_capture_operation_uses_manifest_backed_engine(self):
        from feclora.api import _execute_operation
        manifest = SimpleNamespace(image_id="root-image", image_type="logical_volume")
        params = {
            "source": "/dev/vg/root", "image_id": "root-image",
            "compression": "none", "encrypt": False,
        }
        with patch("feclora.api._device", return_value="/dev/vg/root"), \
             patch("feclora.api._security_material", return_value={
                 "age_encryption_available": False,
             }), \
             patch("feclora.api._capture_material", return_value=None), \
             patch("feclora.api._operation_repository", return_value="/tmp/images"), \
             patch("feclora.api._emit"), patch("feclora.api._progress"), \
             patch("feclora.storage.inventory.collect_inventory", return_value={"devices": []}) as inventory, \
             patch("feclora.storage.logical_volume_image_capture.capture_logical_volume_image",
                   return_value=manifest) as capture:
            result = _execute_operation("capture_logical_volume", params, "operation-1")
        self.assertEqual(result["image_id"], "root-image")
        self.assertEqual(result["image_type"], "logical_volume")
        inventory.assert_called_once_with()
        capture.assert_called_once()

    def test_operations_action_returns_durable_local_history(self):
        expected = [{"operation": "capture_disk", "status": "completed"}]
        with patch("feclora.api._operations", return_value=expected):
            self.assertEqual(dispatch({"action": "operations"}), {"operations": expected})

    def test_network_interfaces_action_returns_discovered_bindings(self):
        expected = [{"interface": "enp1s0", "address": "192.0.2.10", "prefix_length": 24,
                     "dhcp_server": None, "binding": "enp1s0|192.0.2.10|24"}]
        with patch("feclora.api._network_interfaces", return_value=expected):
            self.assertEqual(dispatch({"action": "network_interfaces"}), {"interfaces": expected})


    def test_server_certificate_renewal_requires_exact_confirmation(self):
        with self.assertRaisesRegex(APIError, "RENEW SERVER CERTIFICATE"):
            _renew_server_certificate({"confirmation": "renew it"})

    def test_certificate_maintenance_fails_closed_when_service_state_is_unknown(self):
        for result in (
            SimpleNamespace(returncode=1, stdout=""),
        ):
            with self.subTest(result=result), patch(
                "feclora.api.subprocess.run", return_value=result,
            ) as runner:
                with self.assertRaisesRegex(APIError, "renewing the Server TLS certificate is blocked"):
                    from feclora.api import _assert_no_active_deployment_jobs
                    _assert_no_active_deployment_jobs("renewing the Server TLS certificate")
            self.assertEqual(runner.call_args.kwargs["timeout"], 5)

    def test_server_certificate_renewal_refuses_active_deployment_service(self):
        config = SimpleNamespace(
            certificate_file="/etc/feclora/pki/server.crt",
            private_key_file="/etc/feclora/pki/server.key",
            ca_file="/etc/feclora/pki/ca.crt",
            local_identity="URI:feclora-server",
        )
        with patch("feclora.deployment.runtime_config.load_server_runtime_config", return_value=config), patch(
            "feclora.api.subprocess.run", return_value=SimpleNamespace(
                returncode=0, stdout="feclora-deployment@123.service active"
            )
        ), patch("feclora.deployment.managed_pki.renew_server_certificate") as renew:
            with self.assertRaisesRegex(APIError, "stop all active deployment jobs"):
                _renew_server_certificate({"confirmation": "RENEW SERVER CERTIFICATE"})
        renew.assert_not_called()

    def test_server_certificate_renewal_calls_managed_key_preserving_rotation(self):
        config = SimpleNamespace(
            certificate_file="/etc/feclora/pki/server.crt",
            private_key_file="/etc/feclora/pki/server.key",
            ca_file="/etc/feclora/pki/ca.crt",
            local_identity="URI:feclora-server",
        )
        with patch("feclora.deployment.runtime_config.load_server_runtime_config", return_value=config), patch(
            "feclora.api.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="")
        ), patch("feclora.deployment.managed_pki.renew_server_certificate", return_value={
            "certificate_file": "/etc/feclora/pki/server.crt", "ca_fingerprint": "a" * 64,
            "ca_expiry_days": 1200,
        }) as renew, patch(
            "feclora.deployment.managed_pki.certificate_expiry_days", return_value=825
        ):
            result = _renew_server_certificate({"confirmation": "RENEW SERVER CERTIFICATE"})
        renew.assert_called_once_with("/etc/feclora/pki")
        self.assertTrue(result["renewed"])
        self.assertEqual(result["expiry_days"], 825)

    def test_server_keypair_rotation_requires_exact_confirmation_and_is_allowlisted(self):
        with self.assertRaisesRegex(APIError, "ROTATE SERVER TLS KEYPAIR"):
            dispatch({"action": "rotate_server_keypair", "params": {"confirmation": "rotate"}})
        config = SimpleNamespace(
            certificate_file="/etc/feclora/pki/server.crt",
            private_key_file="/etc/feclora/pki/server.key",
            ca_file="/etc/feclora/pki/ca.crt",
            local_identity="URI:feclora-server",
        )
        with patch("feclora.deployment.runtime_config.load_server_runtime_config", return_value=config), patch(
            "feclora.api.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="")
        ), patch(
            "feclora.deployment.managed_pki.rotate_server_keypair", return_value={
                "certificate_file": "/etc/feclora/pki/server.crt",
                "private_key_file": "/etc/feclora/pki/server.key",
                "ca_fingerprint": "a" * 64, "ca_expiry_days": 1200,
                "key_rotated": True,
            }
        ) as rotate, patch(
            "feclora.deployment.managed_pki.certificate_expiry_days", return_value=825
        ):
            result = dispatch({"action": "rotate_server_keypair", "params": {
                "confirmation": "ROTATE SERVER TLS KEYPAIR",
            }})
        rotate.assert_called_once_with("/etc/feclora/pki")
        self.assertTrue(result["rotated"])
        self.assertTrue(result["key_rotated"])
        self.assertEqual(result["expiry_days"], 825)

    def test_server_keypair_rotation_refuses_active_deployment_service(self):
        config = SimpleNamespace(
            certificate_file="/etc/feclora/pki/server.crt",
            private_key_file="/etc/feclora/pki/server.key",
            ca_file="/etc/feclora/pki/ca.crt",
            local_identity="URI:feclora-server",
        )
        with patch("feclora.deployment.runtime_config.load_server_runtime_config", return_value=config), patch(
            "feclora.api.subprocess.run", return_value=SimpleNamespace(
                returncode=0, stdout="feclora-deployment@123.service active"
            )
        ), patch("feclora.deployment.managed_pki.rotate_server_keypair") as rotate:
            with self.assertRaisesRegex(APIError, "stop all active deployment jobs"):
                dispatch({"action": "rotate_server_keypair", "params": {
                    "confirmation": "ROTATE SERVER TLS KEYPAIR",
                }})
        rotate.assert_not_called()

    def test_certificate_status_warns_before_managed_identity_expiry(self):
        config = SimpleNamespace(
            certificate_file="/etc/feclora/pki/server.crt",
            ca_file="/etc/feclora/pki/ca.crt",
            local_identity="URI:feclora-server",
        )
        with patch("feclora.api.os.path.isfile", side_effect=lambda path: path == "/etc/feclora/deployment-server.json"), patch(
            "feclora.deployment.runtime_config.load_server_runtime_config", return_value=config
        ), patch("feclora.deployment.managed_pki.certificate_expiry_days", side_effect=[12, 1200]):
            result = _certificate_status()
        self.assertEqual(result, [{
            "role": "Server", "identity": "URI:feclora-server",
            "expiry_days": 12, "status": "expiring",
            "ca_expiry_days": 1200, "ca_status": "valid",
        }])

    def test_inspect_image_layout_verifies_and_returns_partition_selectors(self):
        import io
        from contextlib import nullcontext
        from pathlib import Path
        table = (
            "label: gpt\nsector-size: 512\n"
            '/dev/sda1 : start=1, size=2, uuid="root-uuid", name="root"\n'
        ).encode("utf-8")
        table_artifact = SimpleNamespace(
            role="partition-table", format="raw", encryption="none", compression="none",
        )
        manifest = SimpleNamespace(
            image_id="source", image_type="disk", source_size_bytes=4096,
            logical_sector_size=512, artifacts=[
                SimpleNamespace(role="disk-image", format="raw"), table_artifact,
            ],
        )
        with patch("feclora.api._image_manifest", return_value=Path("/repo/source.manifest.json")), patch(
            "pathlib.Path.read_text", return_value="{}"
        ), patch("feclora.api.ImageManifest.from_json", return_value=manifest), patch(
            "feclora.api.os.path.isfile", return_value=False
        ), patch("feclora.api._repository", return_value=Path("/repo")), patch(
            "feclora.storage.disk_restore._open_artifact", return_value=nullcontext(io.BytesIO(table))
        ), patch("feclora.storage.disk_restore._verify_stored_artifact"):
            result = __import__("feclora.api", fromlist=["_inspect_image_layout"])._inspect_image_layout(
                {"image_id": "source"}
            )
        self.assertEqual(result["partitions"][0]["selector"], "/dev/sda1")
        self.assertEqual(result["partitions"][0]["size_bytes"], 1024)
        self.assertIn("full disk data artifact", result["message"])

    def test_inspect_image_layout_accepts_verified_partition_bundle(self):
        import io
        from contextlib import nullcontext
        from pathlib import Path
        table = (
            "label: gpt\\nsector-size: 512\\n"
            '/dev/sda1 : start=1, size=2, uuid="root-uuid", name="root"\\n'
        ).encode("utf-8")
        table_artifact = SimpleNamespace(
            role="partition-table", format="raw", encryption="none", compression="none",
        )
        manifest = SimpleNamespace(
            image_id="source", image_type="disk", source_size_bytes=4096,
            logical_sector_size=512,
            partitions=[SimpleNamespace(start_lba=1, size_lba=2)],
            artifacts=[SimpleNamespace(role="partition-image"), table_artifact],
        )
        with patch("feclora.api._image_manifest", return_value=Path("/repo/source.manifest.json")), patch(
            "pathlib.Path.read_text", return_value="{}"
        ), patch("feclora.api.ImageManifest.from_json", return_value=manifest), patch(
            "feclora.api.os.path.isfile", return_value=False
        ), patch("feclora.api._repository", return_value=Path("/repo")), patch(
            "feclora.storage.disk_restore._open_artifact", return_value=nullcontext(io.BytesIO(table))
        ), patch("feclora.storage.disk_restore._verify_stored_artifact"):
            result = __import__("feclora.api", fromlist=["_inspect_image_layout"])._inspect_image_layout(
                {"image_id": "source"}
            )
        self.assertEqual(result["partitions"][0]["selector"], "/dev/sda1")
        self.assertIn("partition bundle layout verified", result["message"])

    def test_partition_extraction_verifies_disk_type_and_publishes_new_manifest(self):
        from pathlib import Path
        manifest = SimpleNamespace(
            image_id="source", image_type="disk",
            artifacts=[SimpleNamespace(encryption="none", role="disk-image", format="raw")],
        )
        extracted = SimpleNamespace(image_id="source-part-abc123", image_type="partition", artifacts=[])
        with patch("feclora.api._image_manifest", return_value=Path("/repo/source.manifest.json")), patch(
            "pathlib.Path.read_text", return_value="{}"
        ), patch("feclora.api.ImageManifest.from_json", return_value=manifest), patch(
            "feclora.api.os.path.isfile", return_value=False
        ), patch(
            "feclora.api._security_material",
            return_value={"age_decryption_available": False},
        ), patch("feclora.api._client_runtime_config", return_value=None), patch(
            "feclora.api._capture_material", return_value=None
        ), patch("feclora.api._repository", return_value=Path("/repo")), patch(
            "feclora.api._persistent_repository"), patch(
            "feclora.storage.disk_image_partition.extract_partition_image",
            return_value=(extracted, "source-part-abc123.manifest.json"),
        ) as extract:
            result = __import__("feclora.api", fromlist=["_execute_operation"])._execute_operation(
                "extract_partition_image", {"image_id": "source", "selector": "PARTUUID=abc"}, "operation-1"
            )
        self.assertEqual(result["image_id"], "source-part-abc123")
        self.assertEqual(result["source_image_id"], "source")
        extract.assert_called_once()

    def test_encrypted_partition_extraction_reencrypts_to_current_recipients(self):
        from pathlib import Path
        manifest = SimpleNamespace(
            image_id="source", image_type="disk",
            artifacts=[SimpleNamespace(encryption="age")],
        )
        extracted = SimpleNamespace(
            image_id="source-part-abc123", image_type="partition",
            artifacts=[SimpleNamespace(encryption="age")],
        )
        with patch("feclora.api._image_manifest", return_value=Path("/repo/source.manifest.json")), patch(
            "pathlib.Path.read_text", return_value="{}"
        ), patch("feclora.api.ImageManifest.from_json", return_value=manifest), patch(
            "feclora.api.os.path.isfile", return_value=False
        ), patch("feclora.api._security_material", return_value={
            "age_decryption_available": True, "age_encryption_available": True,
             
        }), patch("feclora.api._client_runtime_config", return_value=None), patch(
            "feclora.api._capture_material",
            return_value=Path("/etc/feclora/pki/age-recipients.txt"),
        ), patch("feclora.api._repository", return_value=Path("/repo")), patch(
            "feclora.api._persistent_repository"), patch(
            "feclora.storage.disk_image_partition.extract_partition_image",
            return_value=(extracted, "source-part-abc123.manifest.json"),
        ) as extract:
            result = __import__("feclora.api", fromlist=["_execute_operation"])._execute_operation(
                "extract_partition_image", {"image_id": "source", "selector": "PARTUUID=abc"}, "operation-2"
            )
        self.assertTrue(result["encrypted"])
        self.assertEqual(
            extract.call_args.kwargs["age_recipients_file"],
            Path("/etc/feclora/pki/age-recipients.txt"),
        )

    def test_browse_image_is_exposed_as_read_only_action(self):
        expected = {"partition": "/dev/sda1", "filesystem": "ext4", "path": "/", "entries": []}
        with patch("feclora.api._browse_image", return_value=expected) as browse:
            result = dispatch({"action": "browse_image", "params": {
                "image_id": "source", "partition_index": 1, "path": "/",
            }})
        browse.assert_called_once_with({
            "image_id": "source", "partition_index": 1, "path": "/",
        })
        self.assertEqual(result, expected)

    def test_inspect_image_layout_is_exposed_as_read_only_action(self):
        with patch("feclora.api._inspect_image_layout", return_value={"partitions": []}) as inspect:
            result = dispatch({"action": "inspect_image_layout", "params": {"image_id": "source"}})
        inspect.assert_called_once_with({"image_id": "source"})
        self.assertEqual(result, {"partitions": []})

    def test_verify_image_returns_stored_and_decoded_artifact_report(self):
        import io
        from contextlib import nullcontext
        from pathlib import Path
        artifact = SimpleNamespace(
            filename="disk.img", role="disk-image", size_bytes=4,
            sha256="a" * 64, encryption="none", compression="none", format="raw",
        )
        manifest = SimpleNamespace(
            image_id="verified", image_type="disk", source_size_bytes=4,
            artifacts=[artifact],
        )
        with patch("feclora.api._image_manifest", return_value=Path("/repo/verified.manifest.json")), patch(
            "pathlib.Path.read_text", return_value="{}"
        ), patch("feclora.api.ImageManifest.from_json", return_value=manifest), patch(
            "feclora.api.os.path.isfile", return_value=False
        ), patch("feclora.api._security_material", return_value={
             "age_decryption_available": False,
        }), patch("feclora.api._client_runtime_config", return_value=None), patch(
            "feclora.api._repository", return_value=Path("/repo")
        ), patch(
            "feclora.storage.disk_restore._verified_artifact_stream",
            return_value=nullcontext(io.BytesIO(b"data")),
        ), patch("feclora.storage.disk_restore._decoded_stream", side_effect=lambda stream, _compression: stream):
            report = __import__("feclora.api", fromlist=["_verify_image"])._verify_image(
                {"image_id": "verified"}
            )
        self.assertTrue(report["verified"])
        self.assertEqual(report["artifacts"][0]["stored_digest"], "verified")
        self.assertEqual(report["artifacts"][0]["decoded_bytes"], 4)

    def test_verify_image_rejects_decoded_disk_size_mismatch(self):
        import io
        from contextlib import nullcontext
        from pathlib import Path
        artifact = SimpleNamespace(
            filename="disk.img", role="disk-image", size_bytes=3,
            sha256="b" * 64, encryption="none", compression="none", format="raw",
        )
        manifest = SimpleNamespace(
            image_id="wrong-size", image_type="disk", source_size_bytes=4,
            artifacts=[artifact],
        )
        with patch("feclora.api._image_manifest", return_value=Path("/repo/wrong-size.manifest.json")), patch(
            "pathlib.Path.read_text", return_value="{}"
        ), patch("feclora.api.ImageManifest.from_json", return_value=manifest), patch(
            "feclora.api.os.path.isfile", return_value=False
        ), patch("feclora.api._security_material", return_value={
             "age_decryption_available": False,
        }), patch("feclora.api._client_runtime_config", return_value=None), patch(
            "feclora.api._repository", return_value=Path("/repo")
        ), patch(
            "feclora.storage.disk_restore._verified_artifact_stream",
            return_value=nullcontext(io.BytesIO(b"bad")),
        ), patch("feclora.storage.disk_restore._decoded_stream", side_effect=lambda stream, _compression: stream):
            with self.assertRaisesRegex(Exception, "decoded disk artifact size mismatch"):
                __import__("feclora.api", fromlist=["_verify_image"])._verify_image(
                    {"image_id": "wrong-size"}
                )

    def test_partition_extraction_dispatches_to_the_durable_local_operation_queue(self):
        params = {"image_id": "whole-disk", "selector": "PARTUUID=abc"}
        queued = {"operation_id": "operation-123", "state": "queued"}
        with patch("feclora.api._submit_local_operation", return_value=queued) as submit:
            result = dispatch({"action": "extract_partition_image", "params": params})

        submit.assert_called_once_with({
            "operation": "extract_partition_image",
            "operation_params": params,
        })
        self.assertEqual(result, queued)

    def test_symmetric_disk_capture_accepts_one_shot_passphrase(self):
        operation_id = "00000000-0000-4000-8000-000000000001"
        store = Mock()
        store.definition.return_value = {
            "action": "capture_disk",
            "params": {"encrypt_passphrase": True},
        }
        store.status.return_value = {"state": "running"}
        with patch("feclora.api._local_operation_store", return_value=store), \
             patch("feclora.storage.capture_passphrase.provide") as provide:
            result = dispatch({"action": "provide_capture_passphrase", "params": {
                "operation_id": operation_id, "passphrase": "capture secret",
            }})
        self.assertEqual(result, {"operation_id": operation_id, "provided": True})
        provide.assert_called_once_with(operation_id, "capture secret")

    def test_symmetric_disk_capture_rejects_passphrase_for_other_operation(self):
        store = Mock()
        store.definition.return_value = {
            "action": "capture_partition",
            "params": {"encrypt_passphrase": True},
        }
        store.status.return_value = {"state": "running"}
        with patch("feclora.api._local_operation_store", return_value=store):
            with self.assertRaisesRegex(APIError, "not awaiting a passphrase-encrypted disk capture"):
                dispatch({"action": "provide_capture_passphrase", "params": {
                    "operation_id": "00000000-0000-4000-8000-000000000001",
                    "passphrase": "capture secret",
                }})

    def test_cancel_local_operation_stops_active_worker_unit(self):
        operation_id = "00000000-0000-4000-8000-000000000001"
        store = Mock()
        store.status.return_value = {"state": "running"}
        stopped = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch("feclora.api._local_operation_store", return_value=store), \
             patch("feclora.api.subprocess.run", return_value=stopped) as run:
            result = dispatch({"action": "cancel_local_operation", "params": {
                "operation_id": operation_id,
            }})
        self.assertEqual(result, {
            "operation_id": operation_id, "state": "running", "requested": True,
        })
        self.assertEqual(run.call_args.args[0], [
            "/usr/bin/systemctl", "stop", "--no-block",
            f"feclora-local-operation@{operation_id}.service",
        ])

    def test_cancel_local_operation_records_queued_job_without_starting_unit(self):
        operation_id = "00000000-0000-4000-8000-000000000001"
        store = Mock()
        store.status.return_value = {"state": "queued"}
        with patch("feclora.api._local_operation_store", return_value=store):
            result = dispatch({"action": "cancel_local_operation", "params": {
                "operation_id": operation_id,
            }})
        self.assertEqual(result["state"], "cancelled")
        store.append.assert_called_once_with(operation_id, "cancelled", {
            "reason": "cancelled before the worker started",
            "destination_may_be_partial": False,
        })

    def test_cancel_local_operation_rejects_completed_job(self):
        operation_id = "00000000-0000-4000-8000-000000000001"
        store = Mock()
        store.status.return_value = {"state": "completed"}
        with patch("feclora.api._local_operation_store", return_value=store):
            with self.assertRaisesRegex(APIError, "cannot be cancelled"):
                dispatch({"action": "cancel_local_operation", "params": {
                    "operation_id": operation_id,
                }})

    def test_partition_extraction_is_submitted_to_the_durable_worker(self):
        params = {"image_id": "whole-disk", "selector": "PARTUUID=abc"}
        accepted = {"operation_id": "00000000-0000-4000-8000-000000000001", "state": "queued"}
        with patch("feclora.api._submit_local_operation", return_value=accepted) as submit:
            result = dispatch({"action": "extract_partition_image", "params": params})
        submit.assert_called_once_with({
            "operation": "extract_partition_image", "operation_params": params,
        })
        self.assertEqual(result, accepted)

    def test_age_recipient_export_and_refresh_actions_are_allowlisted(self):
        with patch("feclora.deployment.recipient_inventory_export.export_server_age_recipients",
                   return_value={"recipient_count": 2}) as export:
            self.assertEqual(dispatch({"action": "export_server_age_recipients", "params": {
                "export_directory": "/run/media/usb",
            }}), {"recipient_count": 2})
        export.assert_called_once_with({"export_directory": "/run/media/usb"})
        with patch("feclora.deployment.recipient_inventory_refresh.refresh_client_age_recipients",
                   return_value={"recipient_count": 2}) as refresh:
            self.assertEqual(dispatch({"action": "refresh_client_age_recipients", "params": {
                "inventory_path": "/run/media/usb/age-recipients.txt",
            }}), {"recipient_count": 2})
        refresh.assert_called_once_with({"inventory_path": "/run/media/usb/age-recipients.txt"})

    def test_bootstrap_server_requires_exact_parameters(self):
        with self.assertRaisesRegex(APIError, "requires interface"):
            dispatch({"action": "bootstrap_server", "params": {"address": "192.0.2.10"}})

    def test_bootstrap_server_initializes_only_an_assigned_address(self):
        config = SimpleNamespace(
            bind_address="192.0.2.10", port=9443, local_identity="URI:feclora-server",
        )
        with patch("feclora.network.interface_discovery.discover_interface_addresses", return_value=["address"]) as discover, \
             patch("feclora.network.interface_discovery.validate_selected_address") as validate, \
             patch("feclora.deployment.bootstrap.ensure_server_deployment_config", return_value=True) as bootstrap, \
             patch("feclora.deployment.runtime_config.load_server_runtime_config", return_value=config):
            result = dispatch({"action": "bootstrap_server", "params": {
                "interface": "enp1s0", "address": "192.0.2.10", "prefix_length": 24
            }})
        discover.assert_called_once_with("enp1s0")
        validate.assert_called_once_with("enp1s0", "192.0.2.10", 24, ["address"])
        bootstrap.assert_called_once_with("192.0.2.10")
        self.assertTrue(result["created"])
        self.assertEqual(result["bind_address"], "192.0.2.10")

    def test_bootstrap_server_validates_address_and_prefix_before_bootstrap(self):
        with self.assertRaisesRegex(APIError, "prefix_length"):
            dispatch({"action": "bootstrap_server", "params": {
                "interface": "enp1s0", "address": "192.0.2.10", "prefix_length": True
            }})
        with self.assertRaisesRegex(APIError, "IPv4"):
            dispatch({"action": "bootstrap_server", "params": {
                "interface": "enp1s0", "address": "2001:db8::1", "prefix_length": 24
            }})

    def test_validate_pxe_profile_runs_daemon_preflight_without_starting_services(self):
        with patch("feclora.network.pxe_preflight.validate_pxe_configuration") as preflight, \
             patch("feclora.network.interface_discovery.detect_existing_dhcp_server", return_value=None):
            result = dispatch({"action": "validate_pxe_profile", "params": {
                "interface": "enp1s0", "address": "192.0.2.1", "prefix_length": 24,
                "mode": "proxy", "pool_start": None, "pool_end": None,
                "lease_time": "1h", "gateway": None, "dns_server": None,
                "http_port": 8080, "authoritative_confirmed": False,
                "max_clients": None, "max_duration_seconds": None,
            }})
        preflight.assert_called_once()
        self.assertTrue(result["valid"])
        self.assertFalse(result["services_started"])
        self.assertEqual(result["subnet"], "192.0.2.0/24")
        self.assertIsNone(result["max_clients"])
        self.assertIsNone(result["max_duration_seconds"])

    def test_validate_pxe_profile_rejects_existing_dhcp_for_isolated_mode(self):
        with patch("feclora.network.pxe_preflight.validate_pxe_configuration"), \
             patch("feclora.network.interface_discovery.detect_existing_dhcp_server", return_value="192.0.2.254"):
            with self.assertRaisesRegex(APIError, "existing DHCP server"):
                dispatch({"action": "validate_pxe_profile", "params": {
                    "interface": "enp1s0", "address": "192.0.2.1", "prefix_length": 24,
                    "mode": "isolated", "pool_start": "192.0.2.100", "pool_end": "192.0.2.180",
                    "lease_time": "1h", "gateway": None, "dns_server": None,
                    "http_port": 8080, "authoritative_confirmed": True,
                    "max_clients": 20, "max_duration_seconds": None,
                }})

    def test_start_pxe_services_requires_successful_preflight_and_uses_manager(self):
        class Manager:
            def __init__(self): self.started = []
            def start(self, config): self.started.append(config)
            def status(self): return {"active": True, "interface": "enp1s0", "services": {"dnsmasq": "active"}}
        manager = Manager()
        params = {
            "interface": "enp1s0", "address": "192.0.2.1", "prefix_length": 24,
            "mode": "proxy", "pool_start": None, "pool_end": None,
            "lease_time": "1h", "gateway": None, "dns_server": None,
            "http_port": 8080, "authoritative_confirmed": False,
            "max_clients": 20, "max_duration_seconds": None,
        }
        with patch("feclora.network.pxe_preflight.validate_pxe_configuration"), patch("feclora.network.interface_discovery.detect_existing_dhcp_server", return_value=None), patch("feclora.network.pxe_service.PXEServiceManager", return_value=manager):
            result = dispatch({"action": "start_pxe_services", "params": params})
        self.assertTrue(result["active"])
        self.assertEqual(len(manager.started), 1)
        self.assertEqual(manager.started[0].interface, "enp1s0")

    def test_stop_pxe_services_restores_firewall_and_reports_inactive_state(self):
        class Manager:
            def __init__(self):
                self.stopped = False
            def stop(self):
                self.stopped = True
            def status(self):
                return {"active": False, "configured": False, "interface": None, "services": {}}

        manager = Manager()
        with patch("feclora.network.pxe_service.PXEServiceManager", return_value=manager):
            result = dispatch({"action": "stop_pxe_services"})
        self.assertTrue(manager.stopped)
        self.assertFalse(result["active"])
        self.assertIn("previous firewalld zone restored", result["message"])

    def test_stop_pxe_services_reports_incomplete_cleanup(self):
        class Manager:
            def stop(self):
                pass
            def status(self):
                return {"active": True, "configured": True, "interface": "enp1s0",
                        "services": {"dnsmasq": "active"}}

        with patch("feclora.network.pxe_service.PXEServiceManager", return_value=Manager()):
            result = dispatch({"action": "stop_pxe_services"})
        self.assertTrue(result["active"])
        self.assertIn("shutdown is incomplete", result["message"])

    def test_stop_pxe_services_rejects_parameters(self):
        with self.assertRaisesRegex(APIError, "does not accept parameters"):
            dispatch({"action": "stop_pxe_services", "params": {"interface": "enp1s0"}})

    def test_validate_pxe_profile_rejects_unknown_fields(self):
        with self.assertRaisesRegex(APIError, "complete PXE profile"):
            dispatch({"action": "validate_pxe_profile", "params": {"mode": "proxy"}})

    def test_deployment_jobs_returns_empty_before_first_job_exists(self):
        with patch("feclora.api.os.path.lexists", return_value=False):
            self.assertEqual(dispatch({"action": "deployment_jobs"}), {"jobs": [], "inspection_errors": []})

    def test_deployment_jobs_action_is_read_only(self):
        expected = [{"job_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479"}]
        with patch("feclora.api._deployment_jobs", return_value=expected) as list_jobs:
            result = dispatch({"action": "deployment_jobs"})
        self.assertEqual(result, {"jobs": expected, "inspection_errors": []})
        list_jobs.assert_called_once()
        with self.assertRaisesRegex(APIError, "does not accept parameters"):
            dispatch({"action": "deployment_jobs", "params": {"x": 1}})

    def test_deployment_history_keeps_valid_jobs_when_one_journal_is_unreadable(self):
        import tempfile
        from pathlib import Path
        from feclora.deployment.journal import DeploymentJournalError

        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, job_id + ".jsonl").touch()
            Path(directory, "bad-journal.jsonl").touch()
            valid_report = SimpleNamespace(recovery_report=lambda: {
                "job_id": job_id,
                "job": {
                    "operation": "save", "image_id": "capture-1",
                    "transport": "unicast", "authorized_clients": [],
                },
                "job_state": "created", "interrupted": False, "clients": {},
                "progress": {}, "event_count": 1, "last_event": "job_created",
            })

            def inspect(path):
                if Path(path).stem == "bad-journal":
                    raise DeploymentJournalError("journal hash mismatch")
                return valid_report

            with patch("feclora.api.os.path.lexists", return_value=True), \
                 patch("feclora.api._deployment_journal_directory", return_value=Path(directory)), \
                 patch("feclora.deployment.local_control.local_control_request", return_value=None), \
                 patch("feclora.deployment.journal.DeploymentJournal.inspect", side_effect=inspect):
                result = dispatch({"action": "deployment_jobs"})

        self.assertEqual([item["job_id"] for item in result["jobs"]], [job_id])
        self.assertEqual(result["inspection_errors"], [{
            "job_id": "bad-journal", "error": "journal hash mismatch",
        }])

    def test_deployment_job_creation_lock_serializes_processes(self):
        import tempfile
        import threading
        from pathlib import Path
        from feclora.api import _deployment_job_creation_lock

        with tempfile.TemporaryDirectory() as directory:
            first_acquired = threading.Event()
            release_first = threading.Event()
            second_acquired = threading.Event()

            def first():
                with _deployment_job_creation_lock(Path(directory)):
                    first_acquired.set()
                    release_first.wait(3)

            def second():
                first_acquired.wait(3)
                with _deployment_job_creation_lock(Path(directory)):
                    second_acquired.set()

            first_thread = threading.Thread(target=first)
            second_thread = threading.Thread(target=second)
            first_thread.start()
            second_thread.start()
            try:
                self.assertTrue(first_acquired.wait(2))
                self.assertFalse(second_acquired.wait(0.1))
                release_first.set()
                self.assertTrue(second_acquired.wait(2))
            finally:
                release_first.set()
                first_thread.join(3)
                second_thread.join(3)
            self.assertFalse(first_thread.is_alive())
            self.assertFalse(second_thread.is_alive())

    def test_create_deployment_job_requires_exact_job_envelope(self):
        with self.assertRaisesRegex(APIError, "exactly one job object"):
            dispatch({"action": "create_deployment_job", "params": {"job": {}, "extra": True}})

    def test_create_deployment_job_validates_job_before_server_configuration(self):
        invalid_job = {
            "schema_version": 1, "job_id": "not-a-uuid",
            "operation": "save", "image_id": "lab-capture", "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56"],
            "network_interface": "enp1s0", "transport": "unicast",
            "multicast_group": None, "multicast_port": None,
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        }
        with self.assertRaisesRegex(APIError, "job_id must be a UUID"):
            dispatch({"action": "create_deployment_job", "params": {"job": invalid_job}})

    def test_start_deployment_service_accepts_fresh_multicast_restore_journal(self):
        import tempfile
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        journal = SimpleNamespace(recovery_report=lambda: {
            "job_id": job_id, "job": {"transport": "multicast"},
            "job_state": "created", "interrupted": False,
        })
        status = {"job_id": job_id, "job_state": "created", "worker_active": False}
        with tempfile.TemporaryDirectory() as directory, patch(
            "feclora.api._active_deployment_service_status", return_value=None
        ), patch(
            "feclora.api._deployment_journal_directory", return_value=Path(directory)
        ), patch("feclora.deployment.journal.DeploymentJournal.inspect", return_value=journal), patch(
            "feclora.api.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")
        ) as runner, patch("feclora.api._deployment_service_status", return_value=status):
            result = dispatch({"action": "start_deployment_service", "params": {"job_id": job_id}})
        self.assertEqual(result, status)
        self.assertEqual(runner.call_args.args[0], [
            "/usr/bin/systemctl", "start", "feclora-deployment@" + job_id + ".service",
        ])

    def test_start_deployment_service_reconnects_to_active_job_without_revalidating_freshness(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        status = {"job_id": job_id, "job_state": "running", "worker_active": True}
        with patch("feclora.api._active_deployment_service_status", return_value=status), patch(
            "feclora.api.subprocess.run"
        ) as run:
            result = dispatch({"action": "start_deployment_service", "params": {"job_id": job_id}})
        self.assertEqual(result, status)
        run.assert_not_called()

    def test_create_deployment_job_reaches_server_validation_for_multicast(self):
        from feclora.deployment.runtime_config import RuntimeConfigError
        payload = {
            "schema_version": 1, "job_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
            "operation": "restore", "image_id": "lab-image", "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56", "52:54:00:12:34:57"],
            "network_interface": "enp1s0", "transport": "multicast",
            "multicast_group": "239.10.10.10", "multicast_port": 9000,
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        }
        with patch(
            "feclora.deployment.runtime_config.load_server_runtime_config",
            side_effect=RuntimeConfigError("test Server config"),
        ):
            with self.assertRaisesRegex(APIError, "configure the Feclora Server"):
                dispatch({"action": "create_deployment_job", "params": {"job": payload}})

    def test_create_physical_multicast_clone_binds_server_source_identity(self):
        import tempfile
        from pathlib import Path

        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        payload = {
            "schema_version": 1, "job_id": job_id,
            "operation": "clone", "image_id": None,
            "target_type": "disk", "source_device": "/dev/sda",
            "authorized_clients": ["52:54:00:12:34:56", "52:54:00:12:34:57"],
            "network_interface": "enp1s0", "transport": "multicast",
            "multicast_group": "239.10.10.10", "multicast_port": 9000,
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        }
        identity = {
            "path": "/dev/sda", "major_minor": "8:0",
            "sysfs_path": "/sys/devices/pci0000:00/0000:00:01.0/block/sda",
            "wwn": "wwn-source", "serial": "serial-source",
            "size_bytes": 8192, "logical_sector_size": 512,
            "physical_sector_size": 4096, "read_only": True,
            "mountpoints": [], "holders": [], "backs_system": False, "busy": False,
        }
        with tempfile.TemporaryDirectory() as directory:
            with patch("feclora.deployment.runtime_config.load_server_runtime_config", return_value=SimpleNamespace()), \
                 patch("feclora.api.socket.if_nameindex", return_value=[(2, "enp1s0")]), \
                 patch("feclora.api._device", return_value="/dev/sda"), \
                 patch("feclora.api.collect_inventory", return_value={"devices": []}), \
                 patch("feclora.api._find_inventory_device", return_value=[{"path": "/dev/sda", "read_only": True}]), \
                 patch("feclora.storage.source_safety.check_capture_source_safe"), \
                 patch("feclora.network.physical_multicast.build_physical_device_record", return_value=identity) as bind_source, \
                 patch("feclora.api._deployment_journal_directory", return_value=Path(directory)):
                result = dispatch({
                    "action": "create_deployment_job", "params": {"job": payload},
                })
            from feclora.deployment.journal import DeploymentJournal
            report = DeploymentJournal.inspect(
                Path(directory) / (job_id + ".jsonl")
            ).recovery_report()

        self.assertFalse(result["started"])
        self.assertEqual(result["job_state"], "created")
        bind_source.assert_called_once()
        self.assertEqual(report["job"]["source_identity"], identity)

    def test_create_deployment_job_persists_valid_definition_without_starting_io(self):
        import tempfile
        from pathlib import Path
        server_config = SimpleNamespace(
        )
        payload = {
            "schema_version": 1, "job_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
            "operation": "save", "image_id": "lab-capture", "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56"], "network_interface": "enp1s0",
            "transport": "unicast", "multicast_group": None, "multicast_port": None,
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        }
        with tempfile.TemporaryDirectory() as directory:
            with patch("feclora.deployment.runtime_config.load_server_runtime_config", return_value=server_config), patch(
                "feclora.api.socket.if_nameindex", return_value=[(2, "enp1s0")]
            ), patch("feclora.api._images", return_value=[]), patch(
                "feclora.api._deployment_journal_directory", return_value=Path(directory)
            ):
                result = dispatch({"action": "create_deployment_job", "params": {"job": payload}})
                from feclora.deployment.journal import DeploymentJournal
                report = DeploymentJournal.inspect(
                    Path(directory) / (payload["job_id"] + ".jsonl")
                ).recovery_report()
        self.assertFalse(result["started"])
        self.assertEqual(result["job_state"], "created")
        self.assertEqual(report["job"]["image_id"], "lab-capture")
        self.assertEqual(report["job_state"], "created")

    def test_reconcile_deployment_job_requires_exact_operator_confirmation(self):
        import tempfile
        from pathlib import Path
        from feclora.deployment.coordinator import DeploymentCoordinator
        from feclora.deployment.journal import DeploymentJournal

        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        job = {
            "schema_version": 1, "job_id": job_id, "operation": "save",
            "image_id": "lab-capture", "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56"],
            "network_interface": "enp1s0", "transport": "unicast",
            "multicast_group": None, "multicast_port": None,
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        }
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(Path(directory) / f"{job_id}.jsonl", job_id)
            DeploymentCoordinator(DeploymentJob.from_dict(job), event_sink=journal)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00", "job_id": job_id,
                "event": "service_started", "job_state": "created",
            })
            with patch("feclora.api._deployment_journal_directory", return_value=Path(directory)), \
                 patch("feclora.deployment.service._acquire_recovery_lock", side_effect=lambda: os.open(os.devnull, os.O_RDONLY)), \
                 patch("feclora.api.subprocess.run", return_value=SimpleNamespace(
                     returncode=0, stdout="inactive",
                 )):
                with self.assertRaisesRegex(APIError, "confirmation does not match"):
                    dispatch({"action": "reconcile_deployment_job", "params": {
                        "job_id": job_id, "confirmation": "RECONCILE wrong",
                    }})
                result = dispatch({"action": "reconcile_deployment_job", "params": {
                    "job_id": job_id, "confirmation": f"RECONCILE {job_id}",
                }})
                report = DeploymentJournal.inspect(Path(directory) / f"{job_id}.jsonl").recovery_report()
        self.assertEqual(result["job_state"], "failed")
        self.assertFalse(result["interrupted"])
        self.assertTrue(result["operator_reconciled"])
        self.assertEqual(report["last_event"], "operator_reconciled")
        self.assertFalse(report["automatic_resume"])

    def test_reconcile_refuses_active_or_starting_systemd_unit_even_without_ipc(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        for state in ("active", "activating", "deactivating", "reloading"):
            with self.subTest(state=state), patch(
                "feclora.api.subprocess.run",
                return_value=SimpleNamespace(returncode=0, stdout=state),
            ):
                with self.assertRaisesRegex(APIError, "stop the active deployment service"):
                    dispatch({"action": "reconcile_deployment_job", "params": {
                        "job_id": job_id, "confirmation": "RECONCILE " + job_id,
                    }})

    def test_reconcile_fails_closed_when_systemd_state_cannot_be_verified(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with patch(
            "feclora.api.subprocess.run",
            return_value=SimpleNamespace(returncode=1, stdout=""),
        ):
            with self.assertRaisesRegex(APIError, "reconciliation is blocked"):
                dispatch({"action": "reconcile_deployment_job", "params": {
                    "job_id": job_id, "confirmation": "RECONCILE " + job_id,
                }})

    def test_reconcile_deployment_job_rejects_extra_parameters(self):
        with self.assertRaisesRegex(APIError, "exactly job_id and confirmation"):
            dispatch({"action": "reconcile_deployment_job", "params": {
                "job_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
                "confirmation": "RECONCILE f47ac10b-58cc-4372-a567-0e02b2c3d479",
                "force": True,
            }})

    def test_device_paths_are_restricted_to_dev_nodes(self):
        self.assertEqual(_device("/dev/nvme0n1p2", "target"), "/dev/nvme0n1p2")
        for invalid in ("/etc/passwd", "/dev/../etc/shadow", "sda", "/dev/sda;id"):
            with self.subTest(invalid=invalid), self.assertRaises(APIError):
                _device(invalid, "target")

    def test_destructive_action_requires_exact_parameter_set(self):
        with self.assertRaisesRegex(APIError, "parameters do not match"):
            dispatch({"action": "clone_disk", "params": {"source": "/dev/sda", "target": "/dev/sdb"}})

    def test_start_deployment_service_uses_validated_systemd_instance(self):
        import tempfile
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        journal = SimpleNamespace(recovery_report=lambda: {
            "job_id": job_id, "job_state": "created", "interrupted": False,
            "job": {"transport": "unicast"},
        })
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / f"{job_id}.jsonl").write_text("journal\n", encoding="utf-8")
            with patch("feclora.api._deployment_journal_directory", return_value=Path(directory)), \
                 patch("feclora.deployment.journal.DeploymentJournal.inspect", return_value=journal), \
                 patch("feclora.api.subprocess.run", return_value=SimpleNamespace(
                     returncode=0, stdout="", stderr="",
                 )) as runner, patch("feclora.api._deployment_service_status", return_value={
                     "job_id": job_id, "job_state": "created",
                 }):
                result = dispatch({"action": "start_deployment_service", "params": {"job_id": job_id}})
        self.assertEqual(result["job_state"], "created")
        self.assertEqual(runner.call_args.args[0], [
            "/usr/bin/systemctl", "start", "feclora-deployment@" + job_id + ".service",
        ])

    def test_deployment_service_status_requires_canonical_uuid(self):
        with self.assertRaisesRegex(APIError, "canonical UUID"):
            dispatch({"action": "deployment_service_status", "params": {"job_id": "../bad"}})

    def test_arm_deployment_job_uses_root_local_ipc(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with patch("feclora.deployment.local_control.local_control_request", return_value={
            "job_id": job_id, "accepted": True,
        }) as request:
            result = dispatch({"action": "arm_deployment_job", "params": {
                "job_id": job_id, "confirmation": "ARM " + job_id,
            }})
        self.assertTrue(result["accepted"])
        self.assertEqual(request.call_args.args[:2], ("/run/feclora/deployment.sock", "arm"))

    def test_cancel_deployment_job_revokes_its_pxe_answer(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with patch("feclora.deployment.local_control.local_control_request", return_value={
            "job_id": job_id, "accepted": True,
        }), patch("feclora.network.pxe_answer_store.revoke_pxe_answer", return_value=True) as revoke, patch(
            "feclora.network.boot_tree.revoke_unattended_answer_ipxe_script", return_value=True,
        ) as revoke_scripts:
            result = dispatch({"action": "cancel_deployment_job", "params": {
                "job_id": job_id, "confirmation": "CANCEL " + job_id,
            }})
        self.assertTrue(result["accepted"])
        self.assertTrue(result["pxe_answer_revoked"])
        self.assertTrue(result["pxe_boot_scripts_revoked"])
        revoke.assert_called_once_with("/srv/feclora/http", job_id)
        revoke_scripts.assert_called_once_with("/srv/feclora/http", job_id)

    def test_cancel_deployment_job_attempts_both_pxe_cleanups_on_failure(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with patch("feclora.deployment.local_control.local_control_request", return_value={
            "job_id": job_id, "accepted": True,
        }), patch("feclora.network.pxe_answer_store.revoke_pxe_answer", side_effect=OSError("disk error")) as revoke, patch(
            "feclora.network.boot_tree.revoke_unattended_answer_ipxe_script", return_value=True,
        ) as revoke_scripts:
            with self.assertRaisesRegex(APIError, "cancellation was accepted.*PXE cleanup could not be completed"):
                dispatch({"action": "cancel_deployment_job", "params": {
                    "job_id": job_id, "confirmation": "CANCEL " + job_id,
                }})
        revoke.assert_called_once_with("/srv/feclora/http", job_id)
        revoke_scripts.assert_called_once_with("/srv/feclora/http", job_id)

    def test_stop_deployment_service_refuses_active_worker(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with patch("feclora.api._deployment_service_status", return_value={
            "job_id": job_id, "job_state": "running", "worker_active": True, "clients": [],
        }), patch("feclora.api.subprocess.run") as runner:
            with self.assertRaisesRegex(APIError, "while a deployment worker"):
                dispatch({"action": "stop_deployment_service", "params": {"job_id": job_id}})
        runner.assert_not_called()

    def test_active_service_job_is_not_misreported_as_interrupted(self):
        import tempfile
        from pathlib import Path
        from feclora.deployment.journal import DeploymentJournal
        from feclora.deployment.coordinator import DeploymentCoordinator
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        payload = {
            "schema_version": 1, "job_id": job_id, "operation": "save",
            "image_id": "capture-1", "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56"],
            "network_interface": "enp1s0", "transport": "unicast",
            "multicast_group": None, "multicast_port": None,
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        }
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(Path(directory) / (job_id + ".jsonl"), job_id)
            DeploymentCoordinator(DeploymentJob.from_dict(payload), event_sink=journal)
            journal({"timestamp": "2026-11-08T12:00:00+00:00", "job_id": job_id,
                     "event": "service_started", "job_state": "created"})
            with patch("feclora.api.os.path.lexists", return_value=True), \
                 patch("feclora.api._deployment_journal_directory", return_value=Path(directory)), \
                 patch("feclora.deployment.local_control.local_control_request", return_value={"job_id": job_id}):
                jobs = dispatch({"action": "deployment_jobs"})["jobs"]
        self.assertFalse(jobs[0]["interrupted"])
        self.assertTrue(jobs[0]["service_active"])

    def test_reconcile_rejects_a_job_owned_by_the_live_service(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with patch("feclora.api.subprocess.run", return_value=SimpleNamespace(
            returncode=0, stdout="active",
        )):
            with self.assertRaisesRegex(APIError, "stop the active deployment service"):
                dispatch({"action": "reconcile_deployment_job", "params": {
                    "job_id": job_id, "confirmation": "RECONCILE " + job_id,
                }})

    def test_create_unicast_job_rejects_multiple_clients(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        job = {
            "schema_version": 1, "job_id": job_id, "operation": "save",
            "image_id": "capture-1", "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56", "52:54:00:12:34:57"],
            "network_interface": "enp1s0", "transport": "unicast",
            "multicast_group": None, "multicast_port": None,
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        }
        with self.assertRaisesRegex(APIError, "exactly one Client"):
            dispatch({"action": "create_deployment_job", "params": {"job": job}})

    def test_pxe_start_refuses_to_replace_active_deployment_firewall_zone(self):
        params = {
            "interface": "enp1s0", "address": "192.0.2.1", "prefix_length": 24,
            "mode": "proxy", "pool_start": "192.0.2.100", "pool_end": "192.0.2.150",
            "lease_time": "1h", "gateway": "", "dns_server": "192.0.2.1",
            "http_port": 8080, "authoritative_confirmed": False,
            "max_clients": 20, "max_duration_seconds": None,
        }
        with patch("feclora.api._validate_pxe_profile"), \
             patch("feclora.network.pxe_config.PXENetworkConfig", return_value=SimpleNamespace(interface="enp1s0")), \
             patch("feclora.api._active_deployment_service_status", return_value={
                 "network_interface": "enp1s0",
             }), patch("feclora.api._pxe_service_manager") as manager:
            with self.assertRaisesRegex(APIError, "active deployment service"):
                dispatch({"action": "start_pxe_services", "params": params})
        manager.assert_not_called()

    def test_pxe_stop_refuses_to_remove_active_deployment_firewall_zone(self):
        manager = SimpleNamespace(status=lambda: {
            "active": True, "interface": "enp1s0",
        }, stop=Mock())
        with patch("feclora.api._pxe_service_manager", return_value=manager), \
             patch("feclora.api._active_deployment_service_status", return_value={
                 "network_interface": "enp1s0",
             }):
            with self.assertRaisesRegex(APIError, "stop the deployment service"):
                dispatch({"action": "stop_pxe_services"})
        manager.stop.assert_not_called()

    def test_inspect_remote_job_uses_server_authenticated_tls(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        job = DeploymentJob.from_dict({
            "schema_version": 1, "job_id": job_id, "operation": "restore",
            "image_id": "golden-image", "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56"],
            "network_interface": "enp1s0", "transport": "unicast",
            "multicast_group": None, "multicast_port": None,
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        })
        config = SimpleNamespace(
            host="192.0.2.10", port=9443,
            server_identity="URI:feclora-server", mac_address="52:54:00:12:34:56",
            ca_file="/etc/feclora/pki/ca.crt", age_identity_file=None,
            age_recipients_file=None,
        )
        with patch("feclora.deployment.runtime_config.load_client_runtime_config", return_value=config), \
             patch("feclora.network.remote_clone_protocol.create_tls_context", return_value=object()), \
             patch("feclora.network.interface_discovery.discover_interface_addresses", return_value=[
                 SimpleNamespace(address="192.0.2.20"),
             ]), \
             patch("feclora.deployment.control.inspect_deployment_job", return_value=job) as inspect:
            result = dispatch({"action": "inspect_remote_job", "params": {
                "host": "", "job_id": job_id,
                "network_interface": "enp1s0", "source_address": "192.0.2.20",
            }})
        self.assertEqual(result["job"]["job_id"], job_id)
        self.assertEqual(result["host"], "192.0.2.10")
        self.assertEqual(inspect.call_args.args[0], "192.0.2.10")
        self.assertEqual(inspect.call_args.kwargs["mac_address"], config.mac_address)
        self.assertEqual(inspect.call_args.kwargs["source_address"], "192.0.2.20")
        self.assertEqual(inspect.call_args.kwargs["network_interface"], "enp1s0")

    def test_start_client_job_accepts_verified_logical_volume_target(self):
        import stat
        import tempfile
        from pathlib import Path
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            block_info = SimpleNamespace(st_mode=stat.S_IFBLK | 0o600)
            real_stat = os.stat
            inventory = {
                "devices": [{"type": "lvm", "path": "/dev/dm-2", "major_minor": "253:2"}],
                "volume_topology": {"status": "available", "volume_groups": [{
                    "name": "vg0", "status": "healthy", "logical_volumes": [{
                        "name": "data", "path": "/dev/vg0/data", "major_minor": "253:2",
                        "segment_type": "linear", "health": None,
                        "snapshot": False, "hidden": False,
                    }],
                }]},
            }
            with patch("feclora.api._inspect_remote_job", return_value={
                "host": "192.0.2.10", "server_identity": "URI:server",
                "job": {"job_id": job_id, "operation": "restore", "target_type": "logical_volume", "transport": "unicast"},
            }), patch("feclora.api._client_job_directory", return_value=root), \
                 patch("feclora.storage.inventory.collect_inventory", return_value=inventory), \
                 patch("feclora.api.os.stat", side_effect=lambda path: block_info if os.fspath(path) == "/dev/vg0/data" else real_stat(path)), \
                 patch("feclora.api.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")), \
                 patch("feclora.api._client_job_status", return_value={"job_id": job_id, "phase": "connecting"}):
                result = dispatch({"action": "start_client_job", "params": {
                    "host": "192.0.2.10", "job_id": job_id, "device_path": "/dev/vg0/data",
                    "confirmation": "ERASE /dev/vg0/data", "compression": "gzip",
                    "network_interface": "enp1s0", "source_address": "192.0.2.20",
                    "igmp_confirmed": False,
                }})
            request = json.loads((root / (job_id + ".request.json")).read_text(encoding="utf-8"))
        self.assertEqual(result["phase"], "connecting")
        self.assertEqual(request["device_path"], "/dev/vg0/data")

    def test_start_client_job_persists_private_request_and_starts_systemd_unit(self):
        import stat
        import tempfile
        from pathlib import Path
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            block_info = SimpleNamespace(st_mode=stat.S_IFBLK | 0o600)
            real_stat = os.stat
            with patch("feclora.api._inspect_remote_job", return_value={
                "host": "192.0.2.10", "server_identity": "URI:server",
                "job": {"job_id": job_id, "operation": "restore", "target_type": "disk", "transport": "unicast"},
            }), patch("feclora.api._client_job_directory", return_value=root), \
                 patch("feclora.storage.inventory.collect_inventory", return_value={
                     "devices": [{"type": "disk", "path": "/dev/sda", "children": []}],
                 }), patch("feclora.api.os.stat", side_effect=lambda path, *args, **kwargs: block_info if os.fspath(path) == "/dev/sda" else real_stat(path, *args, **kwargs)), \
                 patch("feclora.api.subprocess.run", return_value=SimpleNamespace(
                     returncode=0, stdout="", stderr="",
                 )) as runner, patch("feclora.api._client_job_status", return_value={
                     "job_id": job_id, "phase": "connecting",
                 }):
                result = dispatch({"action": "start_client_job", "params": {
                    "host": "192.0.2.10", "job_id": job_id, "device_path": "/dev/sda",
                    "confirmation": "ERASE /dev/sda", "compression": "gzip",
                    "network_interface": "enp1s0", "source_address": "192.0.2.20",
                    "igmp_confirmed": False,
                }})
            request = json.loads((root / (job_id + ".request.json")).read_text(encoding="utf-8"))
        self.assertEqual(result["phase"], "connecting")
        self.assertEqual(request["device_path"], "/dev/sda")
        self.assertEqual(request["network_interface"], "enp1s0")
        self.assertEqual(request["source_address"], "192.0.2.20")
        self.assertFalse(request["igmp_confirmed"])
        self.assertEqual(runner.call_args.args[0], [
            "/usr/bin/systemctl", "start", "feclora-client@" + job_id + ".service",
        ])

    def test_start_client_clone_uses_erase_confirmation(self):
        import stat
        import tempfile
        from pathlib import Path
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            block_info = SimpleNamespace(st_mode=stat.S_IFBLK | 0o600)
            real_stat = os.stat
            with patch("feclora.api._inspect_remote_job", return_value={
                "host": "192.0.2.10", "server_identity": "URI:server",
                "job": {"job_id": job_id, "operation": "clone", "target_type": "disk", "transport": "unicast"},
            }), patch("feclora.api._client_job_directory", return_value=root), \
                 patch("feclora.storage.inventory.collect_inventory", return_value={
                     "devices": [{"type": "disk", "path": "/dev/sda", "children": []}],
                 }), patch("feclora.api.os.stat", side_effect=lambda path, *args, **kwargs: block_info if os.fspath(path) == "/dev/sda" else real_stat(path, *args, **kwargs)), \
                 patch("feclora.api.subprocess.run", return_value=SimpleNamespace(
                     returncode=0, stdout="", stderr="",
                 )), patch("feclora.api._client_job_status", return_value={
                     "job_id": job_id, "phase": "connecting",
                 }):
                result = dispatch({"action": "start_client_job", "params": {
                    "host": "192.0.2.10", "job_id": job_id, "device_path": "/dev/sda",
                    "confirmation": "ERASE /dev/sda", "compression": "gzip",
                    "network_interface": "enp1s0", "source_address": "192.0.2.20",
                    "igmp_confirmed": False,
                }})
            request = json.loads((root / (job_id + ".request.json")).read_text(encoding="utf-8"))
        self.assertEqual(result["phase"], "connecting")
        self.assertEqual(request["confirmation"], "ERASE /dev/sda")

    def test_start_client_job_rejects_image_protection_flags_for_restore(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with patch("feclora.api._inspect_remote_job", return_value={
            "host": "192.0.2.10", "server_identity": "URI:server",
            "job": {"job_id": job_id, "operation": "restore", "target_type": "disk", "transport": "unicast"},
        }):
            with self.assertRaisesRegex(APIError, "valid only for Client save jobs"):
                dispatch({"action": "start_client_job", "params": {
                    "host": "192.0.2.10", "job_id": job_id, "device_path": "/dev/sda",
                    "confirmation": "ERASE /dev/sda", "compression": "gzip",
                    "network_interface": "enp1s0", "source_address": "192.0.2.20",
                    "igmp_confirmed": False, "image_encrypt": True,
                }})

    def test_start_client_save_persists_age_encryption_choice(self):
        import stat
        import tempfile
        from pathlib import Path
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        config = SimpleNamespace(
            age_recipients_file="/pki/recipients.txt",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            block_info = SimpleNamespace(st_mode=stat.S_IFBLK | 0o600)
            real_stat = os.stat
            with patch("feclora.api._inspect_remote_job", return_value={
                "host": "192.0.2.10", "server_identity": "URI:server",
                "job": {"job_id": job_id, "operation": "save", "target_type": "disk", "transport": "unicast"},
            }), patch("feclora.deployment.runtime_config.load_client_runtime_config", return_value=config), patch(
                "feclora.api.os.path.isfile", return_value=True
            ), patch("feclora.api.shutil.which", return_value="/usr/bin/tool"), patch(
                "feclora.api._client_job_directory", return_value=root
            ), patch("feclora.storage.inventory.collect_inventory", return_value={
                "devices": [{"type": "disk", "path": "/dev/sda", "children": []}],
            }), patch(
                "feclora.api.os.stat",
                side_effect=lambda path, *args, **kwargs: block_info if os.fspath(path) == "/dev/sda" else real_stat(path, *args, **kwargs),
            ), patch("feclora.api.subprocess.run", return_value=SimpleNamespace(
                returncode=0, stdout="", stderr="",
            )), patch("feclora.api._client_job_status", return_value={
                "job_id": job_id, "phase": "connecting",
            }):
                result = dispatch({"action": "start_client_job", "params": {
                    "host": "192.0.2.10", "job_id": job_id, "device_path": "/dev/sda",
                    "confirmation": "READ /dev/sda", "compression": "gzip",
                    "network_interface": "enp1s0", "source_address": "192.0.2.20",
                    "igmp_confirmed": False, "image_encrypt": True,
                }})
            request = json.loads((root / (job_id + ".request.json")).read_text(encoding="utf-8"))
        self.assertEqual(result["phase"], "connecting")
        self.assertTrue(request["image_encrypt"])

    def test_start_client_job_preflights_and_persists_multicast_interface(self):
        import stat
        import tempfile
        from pathlib import Path
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            block_info = SimpleNamespace(st_mode=stat.S_IFBLK | 0o600)
            real_stat = os.stat
            preflight = SimpleNamespace(
                interface="enp1s0", ipv4_address="192.0.2.20",
                warnings=("Verify IGMP snooping and querier.",),
            )
            with patch("feclora.api._inspect_remote_job", return_value={
                "host": "192.0.2.10", "server_identity": "URI:server",
                "job": {
                    "job_id": job_id, "operation": "clone", "target_type": "disk",
                    "transport": "multicast", "multicast_group": "239.10.10.10",
                },
            }), patch("feclora.api.socket.if_nameindex", return_value=[(2, "enp1s0")]), \
                 patch("feclora.network.multicast_preflight.inspect_multicast_interface", return_value=preflight) as inspect, \
                 patch("feclora.api._client_job_directory", return_value=root), \
                 patch("feclora.storage.inventory.collect_inventory", return_value={
                     "devices": [{"type": "disk", "path": "/dev/sda", "children": []}],
                 }), patch("feclora.api.os.stat",
                           side_effect=lambda path, *args, **kwargs: block_info if os.fspath(path) == "/dev/sda" else real_stat(path, *args, **kwargs)), \
                 patch("feclora.api.subprocess.run", return_value=SimpleNamespace(
                     returncode=0, stdout="", stderr="",
                 )), patch("feclora.api._client_job_status", return_value={
                     "job_id": job_id, "phase": "connecting",
                 }):
                result = dispatch({"action": "start_client_job", "params": {
                    "host": "192.0.2.10", "job_id": job_id, "device_path": "/dev/sda",
                    "confirmation": "ERASE /dev/sda", "compression": "gzip",
                    "network_interface": "enp1s0",
                    "igmp_confirmed": True,
                }})
            request = json.loads((root / (job_id + ".request.json")).read_text(encoding="utf-8"))
        inspect.assert_called_once_with("enp1s0", "239.10.10.10", role="receiver")
        self.assertEqual(request["network_interface"], "enp1s0")
        self.assertTrue(request["igmp_confirmed"])
        self.assertEqual(result["multicast_preflight"]["warnings"], list(preflight.warnings))

    def test_client_job_status_marks_nonterminal_inactive_service_interrupted(self):
        job_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        with patch("feclora.api._client_job_paths", return_value=(Path("/tmp/request"), Path("/tmp/status"))), \
             patch("feclora.api._read_client_job_status", return_value={
                 "job_id": job_id, "phase": "running",
             }), patch("feclora.api.subprocess.run", return_value=SimpleNamespace(returncode=3)):
            result = dispatch({"action": "client_job_status", "params": {"job_id": job_id}})
        self.assertFalse(result["unit_active"])
        self.assertTrue(result["interrupted"])



    def test_apply_network_profile_api_passes_validated_fields(self):
        expected = {"uuid": "12345678-1234-1234-1234-123456789abc", "interface": "enp1s0", "method": "auto", "address": "192.0.2.20/24"}
        params = {
            "uuid": expected["uuid"], "interface": "enp1s0", "method": "auto",
            "address": None, "prefix_length": None, "gateway": None, "dns": [],
        }
        with patch("feclora.network.profile_apply.apply_ipv4_profile", return_value=expected) as apply:
            self.assertEqual(dispatch({"action": "apply_network_profile", "params": params}), expected)
        apply.assert_called_once_with(
            uuid=params["uuid"], interface="enp1s0", method="auto",
            address=None, prefix_length=None, gateway=None, dns=[], rollback_timeout=120,
        )


    def test_network_connection_profiles_api_returns_sanitized_inventory(self):
        expected = [{"uuid": "12345678-1234-1234-1234-123456789abc", "name": "LAN"}]
        with patch("feclora.network.connection_profiles.list_connection_profiles", return_value=expected):
            self.assertEqual(dispatch({"action": "network_connection_profiles"}), {"profiles": expected})
        with self.assertRaisesRegex(APIError, "does not accept parameters"):
            dispatch({"action": "network_connection_profiles", "params": {"password": "secret"}})


    def test_systemd_credential_api_imports_protected_source_without_returning_secret(self):
        stored = {"id": "nas", "kind": "ssh-key", "name": "feclora-nas-ssh-key", "path": "/etc/credstore.encrypted/feclora/feclora-nas-ssh-key.cred"}
        with patch("feclora.storage.credential_source.read_source_file", return_value=b"private-key-bytes") as read_source:
            with patch("feclora.storage.systemd_credential_store.SystemdCredentialStore.put", return_value=stored) as put:
                result = dispatch({"action": "put_systemd_credential", "params": {
                    "id": "nas", "kind": "ssh-key", "source_file": "/root/nas.key", "replace": False,
                }})
        read_source.assert_called_once_with("/root/nas.key")
        put.assert_called_once_with("nas", "ssh-key", b"private-key-bytes", replace=False)
        self.assertEqual(result, {"credential": stored})
        with self.assertRaisesRegex(APIError, "replace must be boolean"):
            dispatch({"action": "put_systemd_credential", "params": {
                "id": "nas", "kind": "ssh-key", "source_file": "/root/nas.key", "replace": "yes",
            }})

    def test_systemd_credential_api_rejects_unknown_kinds_before_io(self):
        with patch("feclora.storage.credential_source.read_source_file") as read_source:
            with self.assertRaisesRegex(APIError, "unsupported credential kind"):
                dispatch({"action": "put_systemd_credential", "params": {
                    "id": "nas", "kind": "legacy-plaintext", "source_file": "/root/nas.key", "replace": False,
                }})
            read_source.assert_not_called()
        with self.assertRaisesRegex(APIError, "unsupported credential kind"):
            dispatch({"action": "remove_systemd_credential", "params": {
                "id": "nas", "kind": "legacy-plaintext",
            }})

    def test_systemd_credential_removal_rejects_saved_repository_reference(self):
        with patch("feclora.storage.systemd_credential_store.SystemdCredentialStore._path", return_value="/etc/credstore.encrypted/feclora/feclora-nas-ssh-key.cred"):
            with patch("feclora.storage.systemd_credential_store.SystemdCredentialStore.lifecycle_lock", return_value=nullcontext()):
                with patch("feclora.api._remote_repository_manager") as manager:
                    manager.return_value.credential_is_referenced.return_value = True
                    with self.assertRaisesRegex(APIError, "still referenced by a saved repository"):
                        dispatch({"action": "remove_systemd_credential", "params": {"id": "nas", "kind": "ssh-key"}})

    def test_systemd_credential_api_removes_by_reference_only(self):
        with patch("feclora.storage.systemd_credential_store.SystemdCredentialStore.lifecycle_lock", return_value=nullcontext()):
            with patch("feclora.api._remote_repository_manager") as manager:
                manager.return_value.credential_is_referenced.return_value = False
                with patch("feclora.storage.systemd_credential_store.SystemdCredentialStore.remove") as remove:
                    result = dispatch({"action": "remove_systemd_credential", "params": {"id": "nas", "kind": "ssh-key"}})
        remove.assert_called_once_with("nas", "ssh-key")
        self.assertEqual(result, {"removed": True, "id": "nas", "kind": "ssh-key"})

    def test_systemd_credentials_api_lists_encrypted_references_only(self):
        expected = [{"id": "nas", "kind": "ssh-key", "name": "feclora-nas-ssh-key", "path": "/etc/credstore.encrypted/feclora/feclora-nas-ssh-key.cred"}]
        with patch("feclora.storage.systemd_credential_store.SystemdCredentialStore.list", return_value=expected):
            self.assertEqual(dispatch({"action": "systemd_credentials"}), {"credentials": expected})
        with self.assertRaisesRegex(APIError, "does not accept parameters"):
            dispatch({"action": "systemd_credentials", "params": {"secret": "must-not-be-accepted"}})


    def test_s3_inventory_and_connection_check_hold_usage_leases(self):
        manager = Mock()
        manager.acquire_usage_lock.return_value = 41
        manager.repository.return_value.list_images.return_value = [
            {"image_id": "golden", "image_type": "disk"},
        ]
        manager.check.return_value = {"id": "archive", "reachable": True}
        with patch("feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=manager), \
             patch("feclora.api.os.close") as close:
            self.assertEqual(dispatch({
                "action": "check_s3_repository", "params": {"id": "archive"},
            }), {"id": "archive", "reachable": True})
            self.assertEqual(dispatch({
                "action": "s3_repository_images", "params": {"repository_id": "archive"},
            }), {"images": [{"image_id": "golden", "image_type": "disk"}]})
        self.assertEqual(manager.acquire_usage_lock.call_count, 2)
        manager.check.assert_called_once_with("archive")
        manager.repository.assert_called_once_with("archive")
        self.assertEqual([call.args[0] for call in close.call_args_list], [41, 41])

    def test_remote_repository_actions_are_exposed_through_allowlisted_dispatch(self):
        manager = Mock()
        manager.list.return_value = [{"id": "images", "mounted": False}]
        manager.add.return_value = {"id": "images", "provider": "sshfs"}
        manager.mount.return_value = {"id": "images", "mounted": True}
        manager.unmount.return_value = {"id": "images", "mounted": False}
        manager.remove.return_value = {"id": "images", "removed": True}
        definition = {
            "id": "images", "provider": "sshfs", "host": "nas.example.net",
            "remote_path": "/images", "username": "backup",
            "credential_file": None, "identity_file": "/etc/feclora/id_ed25519",
            "known_hosts_file": "/etc/feclora/known_hosts", "port": 22,
            "read_only": True,
        }
        with patch("feclora.api._remote_repository_manager", return_value=manager), \
             patch("feclora.api._repository_namespace_lock", return_value=nullcontext()), \
             patch("feclora.storage.s3_repository_manager.S3RepositoryManager.list", return_value=[]):
            self.assertEqual(dispatch({"action": "remote_repositories"}), {
                "repositories": [{"id": "images", "mounted": False}],
            })
            self.assertEqual(dispatch({"action": "add_remote_repository", "params": definition}),
                             {"id": "images", "provider": "sshfs"})
            self.assertEqual(dispatch({"action": "mount_remote_repository", "params": {"id": "images"}}),
                             {"id": "images", "mounted": True})
            self.assertEqual(dispatch({"action": "unmount_remote_repository", "params": {"id": "images"}}),
                             {"id": "images", "mounted": False})
            self.assertEqual(dispatch({"action": "remove_remote_repository", "params": {"id": "images"}}),
                             {"id": "images", "removed": True})
        manager.add.assert_called_once_with("images", {
            key: value for key, value in definition.items() if key != "id"
        })
        manager.mount.assert_called_once_with("images")
        manager.unmount.assert_called_once_with("images")
        manager.remove.assert_called_once_with("images")

    def test_remote_repository_update_and_check_dispatch(self):
        manager = Mock()
        manager.update.return_value = {"id": "images", "updated": True}
        manager.check.return_value = {"id": "images", "mounted": True, "verified": True}
        definition = {
            "id": "images", "provider": "nfs", "host": "nas.example.net",
            "remote_path": "/exports/images", "username": None,
            "credential_file": None, "identity_file": None, "known_hosts_file": None,
            "port": None, "read_only": True,
        }
        with patch("feclora.api._remote_repository_manager", return_value=manager), \
             patch("feclora.storage.s3_repository_manager.S3RepositoryManager.list", return_value=[]):
            self.assertEqual(dispatch({"action": "update_remote_repository", "params": definition}),
                             {"id": "images", "updated": True})
            self.assertEqual(dispatch({"action": "check_remote_repository", "params": {"id": "images"}}),
                             {"id": "images", "mounted": True, "verified": True})
        manager.update.assert_called_once_with("images", {key: value for key, value in definition.items() if key != "id"})
        manager.check.assert_called_once_with("images")

    def test_remote_repository_add_rejects_extra_fields(self):
        with patch("feclora.api._remote_repository_manager"):
            with self.assertRaisesRegex(APIError, "missing or unknown fields"):
                dispatch({"action": "add_remote_repository", "params": {"id": "x", "password": "secret"}})


    def test_repository_images_action_lists_only_selected_verified_repository(self):
        expected = [{"image_id": "golden", "image_type": "disk"}]
        with patch("feclora.api._images", return_value=expected) as images:
            self.assertEqual(dispatch({"action": "repository_images", "params": {"repository_id": "nas-images"}}), {"images": expected})
        images.assert_called_once_with("nas-images")


    def test_remote_manifest_inventory_propagates_directory_io_failure(self):
        from feclora.api import _filesystem_images
        with patch("feclora.api.os.scandir", side_effect=OSError("stale NFS handle")):
            with self.assertRaisesRegex(OSError, "stale NFS handle"):
                _filesystem_images(Path("/mnt/feclora/nas-images"))

    def test_local_manifest_inventory_allows_missing_repository_directory(self):
        from feclora.api import _filesystem_images
        with patch("feclora.api.os.scandir", side_effect=FileNotFoundError("missing")):
            self.assertEqual(_filesystem_images(Path("/var/lib/feclora/images"), missing_ok=True), [])

    def test_remote_repository_inventory_holds_shared_lease_through_manifest_scan(self):
        from feclora.api import _images
        expected = [{"image_id": "golden", "image_type": "disk"}]
        manager = Mock()
        manager.acquire_usage_lock.return_value = 123
        manager.resolve.return_value = "/mnt/feclora/nas-images"
        with patch(
            "feclora.storage.s3_repository_manager.S3RepositoryManager",
            return_value=SimpleNamespace(list=lambda: []),
        ), patch("feclora.api._remote_repository_manager", return_value=manager), patch(
            "feclora.api._filesystem_images", return_value=expected,
        ) as scan, patch("feclora.api.os.close") as close:
            self.assertEqual(_images("nas-images"), expected)
        manager.acquire_usage_lock.assert_called_once_with("nas-images")
        manager.resolve.assert_called_once_with("nas-images", write=False)
        scan.assert_called_once_with(Path("/mnt/feclora/nas-images"))
        close.assert_called_once_with(123)

    def test_remote_repository_inventory_releases_lease_when_scan_fails(self):
        from feclora.api import _images
        manager = Mock()
        manager.acquire_usage_lock.return_value = 456
        manager.resolve.return_value = "/mnt/feclora/nas-images"
        with patch(
            "feclora.storage.s3_repository_manager.S3RepositoryManager",
            return_value=SimpleNamespace(list=lambda: []),
        ), patch("feclora.api._remote_repository_manager", return_value=manager), patch(
            "feclora.api._filesystem_images", side_effect=OSError("remote read failed"),
        ), patch("feclora.api.os.close") as close:
            with self.assertRaisesRegex(APIError, "remote image inventory failed"):
                _images("nas-images")
        close.assert_called_once_with(456)

    def test_s3_repository_inventory_holds_shared_lease(self):
        from feclora.api import _images
        expected = [{"image_id": "golden", "image_type": "disk"}]
        object_repository = SimpleNamespace(list_images=Mock(return_value=expected))
        manager = SimpleNamespace(
            list=lambda: [{"id": "s3-archive"}],
            acquire_usage_lock=Mock(return_value=789),
            repository=Mock(return_value=object_repository),
        )
        with patch(
            "feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=manager,
        ), patch("feclora.api.os.close") as close:
            self.assertEqual(_images("s3-archive"), expected)
        manager.acquire_usage_lock.assert_called_once_with("s3-archive")
        manager.repository.assert_called_once_with("s3-archive")
        object_repository.list_images.assert_called_once_with()
        close.assert_called_once_with(789)


    def test_operation_repository_resolves_only_verified_remote_mount(self):
        from feclora.api import _operation_repository
        manager = Mock()
        manager.resolve.return_value = "/var/lib/feclora/repositories/images"
        with patch("feclora.api._remote_repository_manager", return_value=manager):
            result = _operation_repository({"repository_id": "images"}, write=True)
        self.assertEqual(str(result), "/var/lib/feclora/repositories/images")
        manager.resolve.assert_called_once_with("images", write=True)

    def test_pxe_answer_source_rejects_repository_id_shared_by_filesystem_and_s3(self):
        from feclora.api import _read_pxe_answer_source
        s3_manager = Mock()
        s3_manager.list.return_value = [{"id": "archive"}]
        filesystem_manager = Mock()
        filesystem_manager.contains.return_value = True
        with patch("feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=s3_manager) as s3, \
             patch("feclora.api._remote_repository_manager", return_value=filesystem_manager):
            with self.assertRaisesRegex(APIError, "ambiguous.*filesystem and S3"):
                _read_pxe_answer_source({
                    "job_id": "00000000-0000-4000-8000-000000000000",
                    "source": "repository",
                    "repository_id": "archive",
                    "source_path": "answer.json",
                })
        filesystem_manager.contains.assert_called_once_with("archive")
        s3_manager.acquire_usage_lock.assert_not_called()
        s3_manager.repository.assert_not_called()

    def test_pxe_answer_source_rejects_invalid_repository_id_before_provider_io(self):
        from feclora.api import _read_pxe_answer_source
        with patch("feclora.storage.s3_repository_manager.S3RepositoryManager") as manager:
            with self.assertRaisesRegex(APIError, "repository_id is invalid"):
                _read_pxe_answer_source({
                    "job_id": "00000000-0000-4000-8000-000000000000",
                    "source": "repository",
                    "repository_id": "../images",
                    "source_path": "answer.json",
                })
        manager.assert_not_called()

    def test_operation_repository_rejects_invalid_repository_id(self):
        from feclora.api import _operation_repository
        with self.assertRaisesRegex(APIError, "repository_id is invalid"):
            _operation_repository({"repository_id": "../images"}, write=False)

    def test_operation_repository_context_rejects_repository_id_shared_by_filesystem_and_s3(self):
        from feclora.api import _operation_repository_context
        s3_manager = Mock()
        s3_manager.list.return_value = [{"id": "archive"}]
        filesystem_manager = Mock()
        filesystem_manager.contains.return_value = True
        with patch("feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=s3_manager), \
             patch("feclora.api._remote_repository_manager", return_value=filesystem_manager):
            with self.assertRaisesRegex(APIError, "ambiguous.*filesystem and S3"):
                with _operation_repository_context({"repository_id": "archive"}, write=False):
                    self.fail("ambiguous repository IDs must not select either backend")
        filesystem_manager.contains.assert_called_once_with("archive")
        filesystem_manager.acquire_usage_lock.assert_not_called()
        s3_manager.acquire_usage_lock.assert_not_called()

    def test_s3_image_inventory_rejects_repository_id_shared_with_filesystem_backend(self):
        from feclora.api import _images
        s3_manager = Mock()
        s3_manager.list.return_value = [{"id": "archive"}]
        filesystem_manager = Mock()
        filesystem_manager.contains.return_value = True
        with patch("feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=s3_manager), \
             patch("feclora.api._remote_repository_manager", return_value=filesystem_manager):
            with self.assertRaisesRegex(APIError, "ambiguous.*filesystem and S3"):
                _images("archive")
        s3_manager.acquire_usage_lock.assert_not_called()

    def test_operation_repository_context_rejects_invalid_repository_id_before_provider_io(self):
        from feclora.api import _operation_repository_context
        with patch("feclora.storage.s3_repository_manager.S3RepositoryManager") as manager:
            with self.assertRaisesRegex(APIError, "repository_id is invalid"):
                with _operation_repository_context({"repository_id": "../images"}, write=False):
                    self.fail("invalid repository ID must not enter the operation")
        manager.assert_not_called()

    def test_batch_disk_clone_dispatches_to_durable_local_worker(self):
        params = {
            "source": "/dev/sda",
            "targets": ["/dev/sdb", "/dev/sdc"],
            "confirmation": "CLONE /dev/sda TO /dev/sdb, /dev/sdc",
        }
        with patch("feclora.api._submit_local_operation", return_value={"operation_id": "queued"}) as submit:
            result = dispatch({"action": "clone_disk_batch", "params": params})
        self.assertEqual(result, {"operation_id": "queued"})
        submit.assert_called_once_with({
            "operation": "clone_disk_batch", "operation_params": params,
        })

    def test_local_disk_clone_batch_validates_devices_and_returns_per_target_results(self):
        from feclora.api import _execute_operation
        targets = ["/dev/sdb", "/dev/sdc"]
        confirmation = "CLONE /dev/sda TO /dev/sdb, /dev/sdc"
        expected = {
            "source": "/dev/sda", "target_count": 2, "completed_count": 2,
            "failed_count": 0, "cancelled": False,
            "results": [
                {"target": "/dev/sdb", "status": "completed", "bytes_copied": 4096},
                {"target": "/dev/sdc", "status": "completed", "bytes_copied": 4096},
            ],
        }
        with (
            patch("feclora.api._device", side_effect=lambda value, _label: value),
            patch("feclora.storage.disk_clone_batch.clone_disks", return_value=expected) as clone,
            patch("feclora.api._emit"),
        ):
            result = _execute_operation("clone_disk_batch", {
                "source": "/dev/sda", "targets": targets, "confirmation": confirmation,
            }, "batch-operation")
        self.assertEqual(result["results"], expected["results"])
        clone.assert_called_once()

    def test_local_disk_clone_batch_rejects_bad_target_list_before_clone(self):
        from feclora.api import _execute_operation
        with (
            patch("feclora.api._device", side_effect=lambda value, _label: value),
            patch("feclora.storage.disk_clone_batch.clone_disks") as clone,
            patch("feclora.api._emit"),
        ):
            with self.assertRaisesRegex(APIError, "1 to 32"):
                _execute_operation("clone_disk_batch", {
                    "source": "/dev/sda", "targets": [], "confirmation": "confirm",
                }, "batch-operation")
        clone.assert_not_called()

    def test_local_disk_clone_persists_progress_in_operation_journal(self):
        from feclora.api import _clone_disk_progress
        with patch("feclora.storage.operation_log.record_progress") as record, patch(
            "feclora.api._emit"
        ) as emit:
            _clone_disk_progress(4096, 8192, "Copied data")
        record.assert_called_once_with(4096, 8192)
        emit.assert_called_once_with({
            "event": "progress", "bytes_done": 4096,
            "bytes_total": 8192, "message": "Copied data",
        })



    def test_plain_restore_uses_tls_transport_authentication(self):
        from feclora.api import _execute_operation
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest_path = root / "plain.manifest.json"
            manifest_path.write_text("{}", encoding="utf-8")
            manifest = SimpleNamespace(
                image_id="plain", image_type="disk", artifacts=[],
            )
            client = SimpleNamespace(
                age_identity_file=None,
            )
            params = {
                "image_id": "plain", "target": "/dev/sdb",
                "confirmation": "ERASE /dev/sdb",
            }
            with patch("feclora.api._repository", return_value=root), \
                 patch("feclora.api._operation_repository", return_value=root), \
                 patch("feclora.api._image_manifest", return_value=manifest_path), \
                 patch("feclora.api.ImageManifest.from_json", return_value=manifest), \
                 patch("feclora.api._security_material", return_value={
                     "age_decryption_available": False,
                     
                 }), \
                 patch("feclora.api._client_runtime_config", return_value=client), \
                 patch("feclora.storage.disk_restore.restore_disk") as restore, \
                 patch("feclora.api._emit"):
                result = _execute_operation("restore_disk", params, "restore-plain")
            restore.assert_called_once()
            self.assertTrue(result["verified"])


    def test_security_initialization_does_not_require_optional_image_tools(self):
        from feclora.api import _initialize_security
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            availability = {
                "age_encryption_available": False,
                "age_decryption_available": False,
                
                
            }
            with patch("feclora.api.Path", side_effect=lambda _value: root), \
                 patch("feclora.deployment.managed_pki.initialize_server_pki") as initialize_tls, \
                 patch("feclora.api._security_material", return_value=availability), \
                 patch("feclora.api.shutil.which", return_value=None), \
                 patch("feclora.api.subprocess.run") as run:
                result = _initialize_security()
            initialize_tls.assert_called_once_with(root)
            run.assert_not_called()
            self.assertTrue(result["created"])
            self.assertFalse(result["age_encryption_available"])
            self.assertIn("Ordinary imaging remains available", result["message"])


    def test_verify_image_rejects_raw_partition_decoded_size_mismatch(self):
        import io
        from contextlib import nullcontext
        from pathlib import Path
        artifact = SimpleNamespace(
            filename="partition.img", role="partition-image", size_bytes=3,
            sha256="c" * 64, encryption="none", compression="none", format="raw",
        )
        manifest = SimpleNamespace(
            image_id="wrong-partition-size", image_type="partition", source_size_bytes=4,
            artifacts=[artifact],
        )
        with patch("feclora.api._image_manifest", return_value=Path("/repo/wrong-partition-size.manifest.json")), patch(
            "pathlib.Path.read_text", return_value="{}"
        ), patch("feclora.api.ImageManifest.from_json", return_value=manifest), patch(
            "feclora.api.os.path.isfile", return_value=False
        ), patch("feclora.api._security_material", return_value={
             "age_decryption_available": False,
        }), patch("feclora.api._client_runtime_config", return_value=None), patch(
            "feclora.api._operation_repository", return_value=Path("/repo")
        ), patch(
            "feclora.storage.disk_restore._verified_artifact_stream",
            return_value=nullcontext(io.BytesIO(b"bad")),
        ), patch("feclora.storage.disk_restore._decoded_stream", side_effect=lambda stream, _compression: stream):
            with self.assertRaisesRegex(Exception, "decoded raw partition artifact size mismatch"):
                __import__("feclora.api", fromlist=["_verify_image"])._verify_image(
                    {"image_id": "wrong-partition-size"}
                )


    def test_optional_image_keypair_publication_rolls_back_partial_pair(self):
        from feclora.api import _publish_generated_keypair
        with tempfile.TemporaryDirectory() as root:
            pki = Path(root) / "pki"
            staging = Path(root) / "staging"
            pki.mkdir(mode=0o700)
            staging.mkdir(mode=0o700)
            first_stage, second_stage = staging / "first", staging / "second"
            first_final, second_final = pki / "first", pki / "second"
            first_stage.write_text("first key", encoding="ascii")
            second_stage.write_text("second key", encoding="ascii")
            second_final.write_text("pre-existing", encoding="ascii")
            with self.assertRaisesRegex(APIError, "atomically publish"):
                _publish_generated_keypair(
                    (first_stage, second_stage), (first_final, second_final),
                )
            self.assertFalse(first_final.exists())
            self.assertEqual(second_final.read_text(encoding="ascii"), "pre-existing")

    def test_optional_image_keypair_publication_commits_both_files(self):
        from feclora.api import _publish_generated_keypair
        with tempfile.TemporaryDirectory() as root:
            pki = Path(root) / "pki"
            staging = Path(root) / "staging"
            pki.mkdir(mode=0o700)
            staging.mkdir(mode=0o700)
            staged = (staging / "secret", staging / "public")
            final = (pki / "secret", pki / "public")
            staged[0].write_text("secret", encoding="ascii")
            staged[1].write_text("public", encoding="ascii")
            _publish_generated_keypair(staged, final)
            self.assertEqual(final[0].read_text(encoding="ascii"), "secret")
            self.assertEqual(final[1].read_text(encoding="ascii"), "public")

    def test_create_distributed_restore_from_s3_repository(self):
        payload = self._valid_deployment_payload(operation="restore")
        payload["repository_id"] = "s3-archive"
        config = SimpleNamespace(repository="/repo")
        s3_manager = SimpleNamespace(
            list=lambda: [{"id": "s3-archive", "read_only": True}],
            repository=lambda _identifier: SimpleNamespace(list_images=lambda: [{
                "image_id": payload["image_id"], "image_type": "disk",
                "source_size_bytes": 4096, "encrypted": False,
            }]),
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "feclora.deployment.runtime_config.load_server_runtime_config", return_value=config
        ), patch("feclora.api.socket.if_nameindex", return_value=[(1, "lo")]), patch(
            "feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=s3_manager
        ), patch("feclora.api._deployment_journal_directory", return_value=Path(directory)), patch(
            "feclora.deployment.journal.DeploymentJournal"
        ), patch(
            "feclora.deployment.coordinator.DeploymentCoordinator",
            return_value=SimpleNamespace(state=SimpleNamespace(value="created")),
        ):
            result = dispatch({"action": "create_deployment_job", "params": {"job": payload}})
        self.assertEqual(result["job_state"], "created")

    def test_create_distributed_capture_to_writable_s3_repository(self):
        payload = self._valid_deployment_payload(operation="save")
        payload["repository_id"] = "s3-archive"
        config = SimpleNamespace(repository="/repo")
        s3_manager = SimpleNamespace(
            list=lambda: [{"id": "s3-archive", "read_only": False}],
            repository=lambda _identifier: SimpleNamespace(list_images=lambda: []),
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "feclora.deployment.runtime_config.load_server_runtime_config", return_value=config
        ), patch("feclora.api.socket.if_nameindex", return_value=[(1, "lo")]), patch(
            "feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=s3_manager
        ), patch("feclora.api._deployment_journal_directory", return_value=Path(directory)), patch(
            "feclora.deployment.journal.DeploymentJournal"
        ), patch(
            "feclora.deployment.coordinator.DeploymentCoordinator",
            return_value=SimpleNamespace(state=SimpleNamespace(value="created")),
        ):
            result = dispatch({"action": "create_deployment_job", "params": {"job": payload}})
        self.assertEqual(result["job_state"], "created")

    def test_distributed_capture_rejects_read_only_s3_repository(self):
        payload = self._valid_deployment_payload(operation="save")
        payload["repository_id"] = "s3-archive"
        config = SimpleNamespace(repository="/repo")
        s3_manager = SimpleNamespace(list=lambda: [{"id": "s3-archive", "read_only": True}])
        with patch(
            "feclora.deployment.runtime_config.load_server_runtime_config", return_value=config
        ), patch("feclora.api.socket.if_nameindex", return_value=[(1, "lo")]), patch(
            "feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=s3_manager
        ):
            with self.assertRaisesRegex(APIError, "read-only"):
                dispatch({"action": "create_deployment_job", "params": {"job": payload}})

    def test_create_deployment_job_rejects_ambiguous_s3_repository_ids(self):
        from feclora.api import APIError

        config = SimpleNamespace(repository="/repo")
        s3_manager = SimpleNamespace(
            list=lambda: [{"id": "s3-archive", "read_only": False}],
        )
        for operation in ("save", "restore"):
            with self.subTest(operation=operation):
                payload = self._valid_deployment_payload(operation=operation)
                payload["repository_id"] = "s3-archive"
                with patch(
                    "feclora.deployment.runtime_config.load_server_runtime_config",
                    return_value=config,
                ), patch(
                    "feclora.api.socket.if_nameindex", return_value=[(1, "lo")],
                ), patch(
                    "feclora.storage.s3_repository_manager.S3RepositoryManager",
                    return_value=s3_manager,
                ), patch(
                    "feclora.api._assert_unambiguous_repository_id",
                    side_effect=APIError("repository ID is ambiguous"),
                ) as assert_unambiguous:
                    with self.assertRaisesRegex(APIError, "ambiguous"):
                        dispatch({"action": "create_deployment_job", "params": {"job": payload}})
                assert_unambiguous.assert_called_once_with("s3-archive")

    def _valid_deployment_payload(self, *, operation="restore", transport="unicast"):
        return {
            "schema_version": 1,
            "job_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
            "operation": operation,
            "image_id": "optional-crypto-image",
            "target_type": "disk",
            "authorized_clients": (
                ["52:54:00:12:34:56", "52:54:00:12:34:57"]
                if transport == "multicast" else ["52:54:00:12:34:56"]
            ),
            "network_interface": "lo",
            "transport": transport,
            "multicast_group": "239.10.10.10" if transport == "multicast" else None,
            "multicast_port": 5000 if transport == "multicast" else None,
            "start_policy": "manual",
            "expected_clients": None,
            "start_deadline": None,
        }

    def test_create_multicast_restore_without_age_encryption(self):
        manifest = SimpleNamespace(
            image_type="disk",
            artifacts=[SimpleNamespace(encryption="none", size_bytes=4096)],
        )
        config = SimpleNamespace(
            repository="/repo",
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "feclora.deployment.runtime_config.load_server_runtime_config", return_value=config
        ), patch("feclora.api.socket.if_nameindex", return_value=[(1, "lo")]), patch(
            "feclora.api._image_manifest", return_value=Path(directory) / "optional-crypto-image.manifest.json"
        ), patch("pathlib.Path.read_text", return_value="{}"), patch(
            "feclora.api.ImageManifest.from_json", return_value=manifest
        ), patch("feclora.api._deployment_journal_directory", return_value=Path(directory)), patch(
            "feclora.deployment.journal.DeploymentJournal"
        ), patch(
            "feclora.deployment.coordinator.DeploymentCoordinator",
            return_value=SimpleNamespace(state=SimpleNamespace(value="created")),
        ):
            result = dispatch({
                "action": "create_deployment_job",
                "params": {"job": self._valid_deployment_payload(transport="multicast")},
            })
        self.assertEqual(result["job_state"], "created")
        self.assertEqual(len(result["authorized_clients"]), 2)

    def test_create_unicast_save_without_optional_encryption(self):
        config = SimpleNamespace(
            repository="/repo",
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "feclora.deployment.runtime_config.load_server_runtime_config", return_value=config
        ), patch("feclora.api.socket.if_nameindex", return_value=[(1, "lo")]), patch(
            "feclora.api._images", return_value=[]
        ), patch("feclora.api._deployment_journal_directory", return_value=Path(directory)), patch(
            "feclora.deployment.journal.DeploymentJournal"
        ), patch(
            "feclora.deployment.coordinator.DeploymentCoordinator",
            return_value=SimpleNamespace(state=SimpleNamespace(value="created")),
        ):
            result = dispatch({
                "action": "create_deployment_job",
                "params": {"job": self._valid_deployment_payload(operation="save")},
            })
        self.assertEqual(result["job_state"], "created")

    def test_client_remote_job_inspection_allows_plain_save_and_multicast(self):
        from feclora.deployment.job import DeploymentJob
        config = SimpleNamespace(
            host="192.0.2.2", port=9443,
            ca_file="/pki/ca.crt",
            server_identity="URI:feclora-server",
            mac_address="52:54:00:12:34:56",
            age_identity_file=None, age_recipients_file=None,
        )
        jobs = (
            DeploymentJob.from_dict(self._valid_deployment_payload(operation="save")),
            DeploymentJob.from_dict(self._valid_deployment_payload(transport="multicast")),
        )
        for job in jobs:
            with self.subTest(operation=job.operation, transport=job.transport), patch(
                "feclora.deployment.runtime_config.load_client_runtime_config", return_value=config
            ), patch("feclora.network.remote_clone_protocol.create_tls_context", return_value=object()), patch(
                "feclora.deployment.control.inspect_deployment_job", return_value=job
            ):
                result = dispatch({
                    "action": "inspect_remote_job",
                    "params": {"host": "", "job_id": job.job_id},
                })
            self.assertEqual(result["job"]["job_id"], job.job_id)


    def test_certificate_status_reports_only_server_and_ca_expiry(self):
        server = SimpleNamespace(
            certificate_file="/pki/server.crt", ca_file="/pki/ca.crt",
            local_identity="URI:feclora-server",
        )
        with patch("feclora.api.os.path.isfile", return_value=True), patch(
            "feclora.deployment.runtime_config.load_server_runtime_config", return_value=server
        ), patch(
            "feclora.deployment.managed_pki.certificate_expiry_days",
            side_effect=[20, 900],
        ):
            result = _certificate_status()
        self.assertEqual([item["role"] for item in result], ["Server"])
        self.assertEqual(result[0]["status"], "expiring")
        self.assertEqual(result[0]["ca_status"], "valid")

    def test_filesystem_inventory_lists_only_digest_verified_p2v_images(self):
        from feclora.api import _filesystem_images
        with tempfile.TemporaryDirectory() as root:
            repository = Path(root)
            payload = b"verified-qcow2"
            (repository / "vm.qcow2").write_bytes(payload)
            metadata = {
                "schema_version": 1, "image_id": "vm", "format": "qcow2",
                "source_device": "/dev/sda", "virtual_size_bytes": 8192,
                "file_size_bytes": len(payload), "qcow2_sha256": hashlib.sha256(payload).hexdigest(),
                "verified": True, "bootability_note": "Guest boot may require driver changes.",
            }
            (repository / "vm.p2v.json").write_text(json.dumps(metadata), encoding="utf-8")
            images = _filesystem_images(repository)
            self.assertEqual(images[0]["image_type"], "virtual_disk")
            self.assertFalse(images[0]["importable"])
            metadata["logical_sector_size"] = 512
            (repository / "vm.p2v.json").write_text(json.dumps(metadata), encoding="utf-8")
            images = _filesystem_images(repository)
            self.assertTrue(images[0]["importable"])
            self.assertEqual(images[0]["logical_sector_size"], 512)
            (repository / "vm.qcow2").write_bytes(b"tampered")
            self.assertEqual(_filesystem_images(repository), [])


if __name__ == "__main__":
    unittest.main()


class P2VAPITests(unittest.TestCase):
    def test_p2v_import_operation_uses_selected_filesystem_repository(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        from feclora.api import _execute_operation

        params = {
            "source_image_id": "physical-source",
            "image_id": "physical-native",
            "repository_id": "primary",
        }
        manifest = SimpleNamespace(
            image_id="physical-native", image_type="disk",
            artifacts=(object(), object()),
        )
        with tempfile.TemporaryDirectory() as directory:
            @contextmanager
            def repository_context(*args, **kwargs):
                self.assertEqual(kwargs.get("image_id"), "physical-source")
                yield Path(directory)

            with patch("feclora.api._operation_repository_context", repository_context), \
                 patch("feclora.storage.s3_repository_manager.S3RepositoryManager.list", return_value=[]), \
                 patch("feclora.storage.p2v_import.import_p2v_qcow2", return_value=manifest) as importer:
                result = _execute_operation("import_p2v", params, "p2v-import-test")
        self.assertTrue(result["verified"])
        self.assertEqual(result["image_id"], "physical-native")
        importer.assert_called_once_with(Path(directory), "physical-source", "physical-native")

    def test_p2v_operation_publishes_qcow2_and_metadata_to_filesystem_repository(self):
        from feclora.api import _execute_operation
        with tempfile.TemporaryDirectory() as root:
            repository = Path(root)
            def fake_convert(source, output):
                Path(output).write_bytes(b"verified-qcow2")
                return {
                    "source": source, "output": str(output), "format": "qcow2",
                    "virtual_size_bytes": 8192, "logical_sector_size": 4096,
                    "file_size_bytes": 13, "verified": True,
                }
            with patch("feclora.api._operation_repository", return_value=repository), patch(
                "feclora.storage.p2v.convert_block_device_to_qcow2", side_effect=fake_convert
            ):
                result = _execute_operation(
                    "capture_p2v", {"source": "/dev/sda", "image_id": "vm-disk"}, "p2v-test"
                )
            self.assertTrue(result["verified"])
            self.assertEqual(Path(result["output_path"]).read_bytes(), b"verified-qcow2")
            metadata = json.loads((repository / "vm-disk.p2v.json").read_text())
            self.assertEqual(metadata["format"], "qcow2")
            self.assertEqual(metadata["virtual_size_bytes"], 8192)

    def test_p2v_capture_rejects_ambiguous_s3_repository_id_before_locking(self):
        from unittest.mock import Mock
        from feclora.api import APIError, _execute_operation

        s3_manager = SimpleNamespace(
            list=lambda: [{"id": "shared-archive"}],
            acquire_usage_lock=Mock(),
        )
        params = {
            "source": "/dev/sda", "image_id": "vm-disk",
            "repository_id": "shared-archive",
        }
        with patch("feclora.api._device", return_value="/dev/sda"), patch(
            "feclora.storage.s3_repository_manager.S3RepositoryManager",
            return_value=s3_manager,
        ), patch(
            "feclora.api._assert_unambiguous_repository_id",
            side_effect=APIError("repository ID is ambiguous"),
        ) as assert_unambiguous:
            with self.assertRaisesRegex(APIError, "ambiguous"):
                _execute_operation("capture_p2v", params, "p2v-test")
        assert_unambiguous.assert_called_once_with("shared-archive")
        s3_manager.acquire_usage_lock.assert_not_called()

    def test_p2v_publication_rolls_back_both_files_when_directory_sync_fails(self):
        from feclora.api import _execute_operation
        from feclora.storage.image_publication import ImagePublicationError
        with tempfile.TemporaryDirectory() as root:
            repository = Path(root)
            def fake_convert(source, output):
                Path(output).write_bytes(b"verified-qcow2")
                return {
                    "source": source, "output": str(output), "format": "qcow2",
                    "virtual_size_bytes": 8192, "logical_sector_size": 4096,
                    "file_size_bytes": 13, "verified": True,
                }
            import os
            import stat
            real_fsync = os.fsync
            def fail_directory_sync(fd):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise OSError("sync failed")
                return real_fsync(fd)
            with patch("feclora.api._operation_repository", return_value=repository), \
                 patch("feclora.storage.p2v.convert_block_device_to_qcow2", side_effect=fake_convert), \
                 patch("feclora.storage.image_publication.os.fsync", side_effect=fail_directory_sync):
                with self.assertRaises(ImagePublicationError):
                    _execute_operation(
                        "capture_p2v", {"source": "/dev/sda", "image_id": "vm-disk"}, "p2v-test"
                    )
            self.assertFalse((repository / "vm-disk.qcow2").exists())
            self.assertFalse((repository / "vm-disk.p2v.json").exists())


class P2VS3ExportAPITests(unittest.TestCase):
    def test_s3_export_action_is_submitted_to_durable_worker(self):
        params = {
            "image_id": "vm-disk", "source_repository_id": "s3-archive",
            "destination_repository_id": "nfs-images",
        }
        with patch("feclora.api._submit_local_operation", return_value={"operation_id": "job"}) as submit:
            result = dispatch({"action": "export_p2v_s3", "params": params})
        self.assertEqual(result["operation_id"], "job")
        submit.assert_called_once_with({"operation": "export_p2v_s3", "operation_params": params})

    def test_s3_p2v_export_rejects_ambiguous_source_id_before_locking(self):
        from unittest.mock import Mock
        from feclora.api import APIError, _export_p2v_from_s3

        manager = SimpleNamespace(
            list=lambda: [{"id": "shared-archive"}],
            acquire_usage_lock=Mock(),
        )
        with patch(
            "feclora.storage.s3_repository_manager.S3RepositoryManager",
            return_value=manager,
        ), patch(
            "feclora.api._assert_unambiguous_repository_id",
            side_effect=APIError("repository ID is ambiguous"),
        ) as assert_unambiguous:
            with self.assertRaisesRegex(APIError, "ambiguous"):
                _export_p2v_from_s3({
                    "image_id": "vm-disk", "source_repository_id": "shared-archive",
                })
        assert_unambiguous.assert_called_once_with("shared-archive")
        manager.acquire_usage_lock.assert_not_called()

    def test_s3_p2v_export_verifies_then_publishes_metadata_sidecar_last(self):
        from feclora.api import _export_p2v_from_s3
        class FakeS3Repository:
            def download_p2v(self, image_id, destination):
                payload = b"verified qcow2"
                (Path(destination) / f"{image_id}.qcow2").write_bytes(payload)
                (Path(destination) / f"{image_id}.p2v.json").write_text(
                    json.dumps({
                        "schema_version": 1, "image_id": image_id, "format": "qcow2",
                        "verified": True, "file_size_bytes": len(payload),
                        "qcow2_sha256": hashlib.sha256(payload).hexdigest(),
                    }), encoding="utf-8",
                )
                return Path(destination) / f"{image_id}.p2v.json"
        manager = Mock()
        manager.list.return_value = [{"id": "s3-archive"}]
        manager.repository.return_value = FakeS3Repository()
        with tempfile.TemporaryDirectory() as root:
            with patch("feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=manager), \
                 patch("feclora.api._repository", return_value=Path(root)), \
                 patch("feclora.api._persistent_repository"), \
                 patch("feclora.api.os.close"):
                result = _export_p2v_from_s3({
                    "image_id": "vm-disk", "source_repository_id": "s3-archive",
                })
            output = Path(root)
            self.assertTrue(result["verified"])
            self.assertTrue(result["metadata_committed"])
            self.assertEqual((output / "vm-disk.qcow2").read_bytes(), b"verified qcow2")
            self.assertEqual(json.loads((output / "vm-disk.p2v.json").read_text())["image_id"], "vm-disk")

    def test_s3_p2v_export_never_overwrites_existing_destination(self):
        from feclora.api import _export_p2v_from_s3
        class FakeS3Repository:
            def download_p2v(self, image_id, destination):
                payload = b"verified qcow2"
                (Path(destination) / f"{image_id}.qcow2").write_bytes(payload)
                (Path(destination) / f"{image_id}.p2v.json").write_text(json.dumps({
                    "schema_version": 1, "image_id": image_id, "format": "qcow2",
                    "verified": True, "file_size_bytes": len(payload),
                    "qcow2_sha256": hashlib.sha256(payload).hexdigest(),
                }), encoding="utf-8")
        manager = Mock()
        manager.list.return_value = [{"id": "s3-archive"}]
        manager.repository.return_value = FakeS3Repository()
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "vm-disk.qcow2").write_bytes(b"existing")
            with patch("feclora.storage.s3_repository_manager.S3RepositoryManager", return_value=manager), \
                 patch("feclora.api._repository", return_value=Path(root)), \
                 patch("feclora.api._persistent_repository"), \
                 patch("feclora.api.os.close"):
                with self.assertRaisesRegex(APIError, "refuses to overwrite"):
                    _export_p2v_from_s3({
                        "image_id": "vm-disk", "source_repository_id": "s3-archive",
                    })
            self.assertEqual((Path(root) / "vm-disk.qcow2").read_bytes(), b"existing")

    def test_export_p2v_s3_worker_dispatches_to_verified_export_engine(self):
        from feclora.api import _execute_operation
        params = {"image_id": "vm-disk", "source_repository_id": "s3-archive"}
        with patch("feclora.api._export_p2v_from_s3", return_value={"verified": True}) as export:
            result = _execute_operation("export_p2v_s3", params, "operation-1")
        self.assertTrue(result["verified"])
        export.assert_called_once_with(params)


class CaptureFilesystemPreflightAPITests(unittest.TestCase):
    def test_ext_check_is_explicitly_read_only_and_returns_probe_metadata(self):
        with patch("feclora.storage.filesystem_probe.probe_ext_minimum_size", return_value=4096000) as probe:
            result = dispatch({
                "action": "check_capture_filesystem",
                "params": {"source": "/dev/sdb2", "filesystem": "ext4"},
            })
        probe.assert_called_once_with("/dev/sdb2", filesystem_type="ext4")
        self.assertTrue(result["checked"])
        self.assertTrue(result["read_only"])
        self.assertEqual(result["minimum_size_bytes"], 4096000)
        self.assertEqual(result["checker"], "e2fsck -f -n")

    def test_ntfs_check_uses_information_only_probe(self):
        with patch("feclora.storage.filesystem_probe.probe_ntfs_minimum_size", return_value=8192) as probe:
            result = dispatch({
                "action": "check_capture_filesystem",
                "params": {"source": "/dev/sdc1", "filesystem": "ntfs3"},
            })
        probe.assert_called_once_with("/dev/sdc1", filesystem_type="ntfs3")
        self.assertEqual(result["checker"], "ntfsresize --info")
        self.assertTrue(result["read_only"])

    def test_rejects_unsupported_filesystem_without_running_checker(self):
        with patch("feclora.storage.filesystem_probe.probe_ext_minimum_size") as probe:
            with self.assertRaises(APIError):
                dispatch({
                    "action": "check_capture_filesystem",
                    "params": {"source": "/dev/sdb2", "filesystem": "xfs"},
                })
        probe.assert_not_called()

    def test_xfs_check_uses_no_modify_repair_mode(self):
        with patch("feclora.storage.filesystem_probe.check_xfs_read_only", return_value=10_000) as probe:
            result = dispatch({
                "action": "check_capture_filesystem",
                "params": {"source": "/dev/sdd1", "filesystem": "xfs"},
            })
        probe.assert_called_once_with("/dev/sdd1", filesystem_type="xfs")
        self.assertEqual(result["checker"], "xfs_repair -n")
        self.assertEqual(result["checked_size_bytes"], 10_000)
        self.assertNotIn("minimum_size_bytes", result)
        self.assertTrue(result["read_only"])

    def test_rejects_extra_parameters(self):
        with self.assertRaisesRegex(APIError, "exactly source and filesystem"):
            dispatch({
                "action": "check_capture_filesystem",
                "params": {"source": "/dev/sdb2", "filesystem": "ext4", "repair": True},
            })


class RestoreProfileAPITests(unittest.TestCase):
    def test_create_restore_profile_binds_unique_disk_and_saves_single_use_policy(self):
        from feclora.api import _create_restore_profile
        manifest = SimpleNamespace(
            image_id="golden", image_type="disk", source_size_bytes=10_000_000,
            logical_sector_size=512, artifacts=[SimpleNamespace(role="disk-image", format="raw", encryption="none")],
        )
        inventory = {"devices": [{
            "path": "/dev/sda", "type": "disk", "size_bytes": 20_000_000,
            "logical_sector_size": 512, "mountpoints": [], "children": [],
            "wwn": "naa.5000c50012345678", "serial": "SERIAL-1",
        }]}
        with tempfile.TemporaryDirectory() as root:
            profile_dir = Path(root) / "profiles"
            profile_dir.mkdir()
            with patch("feclora.api._profile_repository", return_value=Path(root)), \
                 patch("feclora.api._image_manifest", return_value=Path(root) / "golden.manifest.json"), \
                 patch("pathlib.Path.read_text", return_value="{}"), \
                 patch("feclora.api.ImageManifest.from_json", return_value=manifest), \
                 patch("feclora.api.collect_inventory", return_value=inventory), \
                 patch("feclora.storage.source_safety.check_capture_source_safe", return_value=None), \
                 patch("feclora.api._restore_profile_directory", return_value=profile_dir), \
                 patch("feclora.storage.restore_profile.save_unattended_restore_profile", side_effect=lambda profile, path: path) as save:
                result = _create_restore_profile({
                    "name": "Lab image", "image_id": "golden",
                    "target_wwn": "naa.5000c50012345678", "target_serial": "SERIAL-1",
                    "expires_at": "2030-01-01T00:00:00Z", "repository_id": "backup",
                })
        profile = save.call_args.args[0]
        self.assertEqual(result["execution_mode"], "unattended")
        self.assertTrue(result["single_use"])
        self.assertEqual(profile.layout_policy, "preserve")
        self.assertTrue(profile.verify_after_restore)
        self.assertEqual(profile.target.wwn, "naa.5000c50012345678")

    def test_create_restore_profile_rejects_ambiguous_target(self):
        from feclora.api import _create_restore_profile
        manifest = SimpleNamespace(
            image_id="golden", image_type="disk", source_size_bytes=10_000_000,
            logical_sector_size=512, artifacts=[SimpleNamespace(role="disk-image", format="raw", encryption="none")],
        )
        inventory = {"devices": [
            {"path": "/dev/sda", "type": "disk", "serial": "DUPLICATE", "size_bytes": 20_000_000, "logical_sector_size": 512, "mountpoints": [], "children": []},
            {"path": "/dev/sdb", "type": "disk", "serial": "DUPLICATE", "size_bytes": 20_000_000, "logical_sector_size": 512, "mountpoints": [], "children": []},
        ]}
        with tempfile.TemporaryDirectory() as root:
            with patch("feclora.api._profile_repository", return_value=Path(root)), \
                 patch("feclora.api._image_manifest", return_value=Path(root) / "golden.manifest.json"), \
                 patch("pathlib.Path.read_text", return_value="{}"), \
                 patch("feclora.api.ImageManifest.from_json", return_value=manifest), \
                 patch("feclora.api.collect_inventory", return_value=inventory), \
                 patch("feclora.storage.restore_profile.save_unattended_restore_profile") as save:
                with self.assertRaisesRegex(APIError, "exactly one detected whole disk"):
                    _create_restore_profile({
                        "name": "Lab image", "image_id": "golden",
                        "target_wwn": None, "target_serial": "DUPLICATE",
                        "expires_at": "2030-01-01T00:00:00Z", "repository_id": "backup",
                    })
        save.assert_not_called()

    def test_restore_profiles_action_lists_empty_directory(self):
        with patch("feclora.api._restore_profile_directory", return_value=Path("/tmp/nonexistent-profiles")):
            with patch("pathlib.Path.glob", return_value=[]):
                self.assertEqual(dispatch({"action": "restore_profiles"}), {"profiles": [], "storage_available": False})

    def test_restore_profile_actions_reject_unexpected_parameters(self):
        with self.assertRaisesRegex(APIError, "mounted filesystem repository_id"):
            dispatch({"action": "restore_profiles", "params": {"path": "/etc/passwd"}})



class ProportionalRestoreDispatchTests(unittest.TestCase):
    def test_proportional_restore_is_submitted_to_durable_worker(self):
        params = {
            "image_id": "golden", "source": "/dev/sda", "target": "/dev/sdb",
            "source_major_minor": "8:0", "target_major_minor": "8:16",
            "confirmation": "ERASE /dev/sdb",
        }
        with patch("feclora.api._submit_local_operation", return_value={"operation_id": "queued"}) as submit:
            result = dispatch({"action": "restore_proportional_disk", "params": params})
        self.assertEqual(result, {"operation_id": "queued"})
        submit.assert_called_once_with({
            "operation": "restore_proportional_disk", "operation_params": params,
        })



class RestoreProfileExecutionDispatchTests(unittest.TestCase):
    def test_execute_restore_profile_is_submitted_to_durable_worker(self):
        params = {
            "profile_id": "12f7b67b-44e0-4d0b-a0b2-58b3d02c04e7",
            "target": "/dev/sdb", "confirmation": "ERASE /dev/sdb",
            "repository_id": "backup",
        }
        with patch("feclora.api._submit_local_operation", return_value={"operation_id": "queued"}) as submit:
            result = dispatch({"action": "execute_restore_profile", "params": params})
        self.assertEqual(result, {"operation_id": "queued"})
        submit.assert_called_once_with({
            "operation": "execute_restore_profile", "operation_params": params,
        })

    def test_restore_profile_storage_rejects_live_root_filesystem(self):
        from feclora.api import _persistent_repository
        with tempfile.TemporaryDirectory() as directory:
            with patch("feclora.api.shutil.which", return_value="/usr/bin/findmnt"), patch(
                "feclora.api.subprocess.run",
                return_value=SimpleNamespace(stdout="ext4 /\n"),
            ):
                with self.assertRaisesRegex(APIError, "dedicated persistent"):
                    _persistent_repository(Path(directory))

    def test_local_image_writes_reject_the_ephemeral_live_repository(self):
        from feclora.api import _operation_repository
        repository = Path("/var/lib/feclora/images")
        with patch("feclora.api._repository", return_value=repository), patch(
            "feclora.api._persistent_repository",
            side_effect=APIError("dedicated persistent mounted filesystem required"),
        ) as verify:
            with self.assertRaisesRegex(APIError, "dedicated persistent"):
                _operation_repository({}, write=True)
        verify.assert_called_once_with(repository)


class PrivilegedHelperDispatchParityTests(unittest.TestCase):
    def test_shell_helper_allowlist_matches_python_dispatch(self):
        root = Path(__file__).resolve().parents[1]
        helper = (root / "feclora/data/feclora-api").read_text(encoding="utf-8")
        api_source = (root / "feclora/api.py").read_text(encoding="utf-8")
        helper_case = re.search(
            r'case "\$1" in\s*(.*?)\s*\)\s*;;',
            helper,
            re.DOTALL,
        )
        self.assertIsNotNone(helper_case, "privileged helper action case must exist")
        helper_actions = {
            item.strip()
            for item in helper_case.group(1).split("|")
            if item.strip()
        }

        dispatch_source = api_source[api_source.index("def dispatch("):]
        dispatch_actions = set(re.findall(r'action\s*==\s*"([a-z0-9_]+)"', dispatch_source))
        for group in re.findall(r'action\s+in\s+\{([^}]+)\}', dispatch_source):
            dispatch_actions.update(re.findall(r'"([a-z0-9_]+)"', group))

        self.assertEqual(helper_actions, dispatch_actions)
