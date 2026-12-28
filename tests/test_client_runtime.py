import json
import shutil
import stat
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from feclora.deployment.client_runtime import (
    ClientImageRuntimeError, execute_client_image_job,
)
from feclora.deployment.control import LocalTargetApproval
from feclora.deployment.job import DeploymentJob


JOB_ID = "f47ac10b-58cc-4372-a567-0e02b2c3d479"


def make_job(operation, target_type="disk"):
    return DeploymentJob.from_dict({
        "schema_version": 2, "job_id": JOB_ID, "operation": operation,
        "image_id": "golden-image", "target_type": target_type, "authorized_clients": ["52:54:00:12:34:56"],
        "network_interface": "enp1s0", "transport": "unicast",
        "start_policy": "manual", "expected_clients": None, "start_deadline": None,
    })


def control_frame(message):
    encoded = json.dumps(message, separators=(",", ":")).encode("ascii")
    return struct.pack("!I", len(encoded)) + encoded


class FakeSocket:
    def __init__(self, incoming=b""):
        self.incoming = bytearray(incoming)
        self.outgoing = bytearray()
        self.timeout = None

    def settimeout(self, value):
        self.timeout = value

    def recv(self, count):
        result = bytes(self.incoming[:count])
        del self.incoming[:count]
        return result

    def sendall(self, data):
        self.outgoing.extend(data)


class ClientImageRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.approval = LocalTargetApproval(
            "/dev/vda", "Virtual disk 1",
            "ERASE /dev/vda",
        )
        self.block_device = SimpleNamespace(st_mode=stat.S_IFBLK)

    def test_restore_receives_image_before_protected_disk_restore(self):
        connection = FakeSocket(control_frame({
            "type": "transfer_offer", "job_id": JOB_ID, "image_id": "golden-image",
        }))
        pre_write_check = lambda: None
        with patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device), \
             patch("feclora.deployment.client_runtime.os.path.isfile", return_value=True), \
             patch("feclora.deployment.client_runtime.receive_image_set", return_value="/repo/golden-image.manifest.json") as receive, \
             patch("feclora.deployment.restore_execution.restore_disk") as restore:
            result = execute_client_image_job(
                make_job("restore"), connection, self.approval,
                repository="/repo",
                transfer_progress_callback=lambda current, total: None,
                pre_write_callback=pre_write_check,
            )
        self.assertTrue(result[0])
        self.assertEqual(connection.timeout, 300)
        receive.assert_called_once()
        self.assertIsNotNone(receive.call_args.kwargs["progress_callback"])
        restore.assert_called_once()
        self.assertEqual(restore.call_args.args[0], "/repo/golden-image.manifest.json")
        self.assertEqual(restore.call_args.kwargs["confirmation"], "ERASE /dev/vda")
        self.assertIs(restore.call_args.kwargs["pre_write_callback"], pre_write_check)

    def test_logical_volume_restore_dispatches_to_local_lv_engine(self):
        connection = FakeSocket(control_frame({
            "type": "transfer_offer", "job_id": JOB_ID, "image_id": "golden-image",
        }))
        with (
            patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device),
            patch("feclora.deployment.client_runtime.receive_image_set", return_value="/repo/golden-image.manifest.json"),
            patch("feclora.deployment.restore_execution.restore_logical_volume") as restore,
        ):
            result = execute_client_image_job(
                make_job("restore", "logical_volume"), connection, self.approval,
                repository="/repo",
            )
        self.assertTrue(result[0])
        restore.assert_called_once()
        self.assertEqual(restore.call_args.args[2], "/dev/vda")
        self.assertEqual(restore.call_args.kwargs["confirmation"], "ERASE /dev/vda")
        self.assertTrue(callable(restore.call_args.kwargs["inventory_provider"]))

    def test_restore_over_plain_tcp(self):
        connection = FakeSocket(control_frame({
            "type": "transfer_offer", "job_id": JOB_ID, "image_id": "golden-image",
        }))
        with patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device), \
             patch("feclora.deployment.client_runtime.receive_image_set", return_value="/repo/golden-image.manifest.json"), \
             patch("feclora.deployment.restore_execution.restore_disk"):
            result = execute_client_image_job(
                make_job("restore"), connection, self.approval,
                repository="/repo",
            )
        self.assertTrue(result[0])

    def test_save_captures_then_announces_transfer(self):
        connection = FakeSocket()
        approval = LocalTargetApproval(
            "/dev/vda", "Virtual disk 1",
            "READ /dev/vda",
        )
        with patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device), \
             patch("feclora.deployment.client_runtime.shutil.which", return_value="/usr/bin/tool"), \
             patch("feclora.deployment.client_runtime.capture_disk") as capture, \
             patch("feclora.deployment.client_runtime.send_image_set") as send:
            result = execute_client_image_job(
                make_job("save"), connection, approval,
                repository="/repo",
                age_passphrase="remote capture phrase",
                encrypt_image=True,
                transfer_progress_callback=lambda current, total: None,
            )
        self.assertTrue(result[0])
        capture.assert_called_once()
        self.assertEqual(capture.call_args.kwargs["age_passphrase"], "remote capture phrase")
        send.assert_called_once()
        self.assertIn(b"transfer_ready", bytes(connection.outgoing))

    def test_logical_volume_save_uses_manifest_backed_lv_capture_and_transfers(self):
        connection = FakeSocket()
        approval = LocalTargetApproval(
            "/dev/vg0/data", "vg0/data logical volume",
            "READ /dev/vg0/data",
        )
        inventory = {"volume_topology": {"status": "available"}}
        with patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device), \
             patch("feclora.deployment.client_runtime.collect_inventory", return_value=inventory), \
             patch("feclora.deployment.client_runtime.capture_logical_volume_image") as capture, \
             patch("feclora.deployment.client_runtime.capture_disk") as disk_capture, \
             patch("feclora.deployment.client_runtime.send_image_set") as send:
            result = execute_client_image_job(
                make_job("save", "logical_volume"), connection, approval,
                repository="/repo",
                age_passphrase="remote capture phrase",
                encrypt_image=True,
                compression="zstd", compression_level=3,
            )
        self.assertTrue(result[0])
        capture.assert_called_once()
        self.assertEqual(capture.call_args.args[:3], (
            "/dev/vg0/data", "golden-image", "/repo",
        ))
        self.assertEqual(capture.call_args.args[3], inventory)
        self.assertEqual(capture.call_args.kwargs["compression"], "zstd")
        self.assertEqual(capture.call_args.kwargs["age_passphrase"], "remote capture phrase")
        disk_capture.assert_not_called()
        send.assert_called_once()
        self.assertEqual(send.call_args.kwargs["expected_image_id"], "golden-image")
        self.assertIn(b"transfer_ready", bytes(connection.outgoing))

    def test_direct_repository_save_commits_without_sending_payload_to_server(self):
        connection = FakeSocket()
        approval = LocalTargetApproval("/dev/vda", "Virtual disk 1", "READ /dev/vda")
        committed = []
        with patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device), \
             patch("feclora.deployment.client_runtime.capture_disk"), \
             patch("feclora.deployment.client_runtime.send_image_set") as send:
            result = execute_client_image_job(
                make_job("save"), connection, approval,
                repository="/client/remote-images", direct_save=True,
                save_image_callback=lambda manifest: committed.append(manifest),
            )
        self.assertTrue(result[0])
        self.assertEqual(committed, ["/client/remote-images/golden-image.manifest.json"])
        send.assert_not_called()
        self.assertIn(b'"direct_repository":true', bytes(connection.outgoing))

    def test_save_without_encryption_does_not_require_a_passphrase(self):
        connection = FakeSocket()
        approval = LocalTargetApproval(
            "/dev/vda", "Virtual disk 1",
            "READ /dev/vda",
        )
        with patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device), \
             patch("feclora.deployment.client_runtime.capture_disk") as capture, \
             patch("feclora.deployment.client_runtime.send_image_set") as send:
            result = execute_client_image_job(
                make_job("save"), connection, approval,
                repository="/repo",
            )
        self.assertTrue(result[0])
        self.assertIn("without age encryption", result[1])
        capture.assert_called_once()
        self.assertIsNone(capture.call_args.kwargs["age_passphrase"])
        send.assert_called_once()

    def test_save_rejects_missing_passphrase_only_when_encryption_is_enabled(self):
        connection = FakeSocket()
        approval = LocalTargetApproval(
            "/dev/vda", "Virtual disk 1",
            "READ /dev/vda",
        )
        with patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device), \
             patch("feclora.deployment.client_runtime.capture_disk") as capture:
            with self.assertRaisesRegex(ClientImageRuntimeError, "valid coordinator age passphrase is required when image encryption is enabled"):
                execute_client_image_job(
                    make_job("save"), connection, approval,
                    repository="/repo",
                    encrypt_image=True,
                )
        capture.assert_not_called()

    def test_remote_luks2_container_partition_restore_uses_verified_partition_engine(self):
        connection = FakeSocket(control_frame({
            "type": "transfer_offer", "job_id": JOB_ID, "image_id": "golden-image",
        }))
        with (
            patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device),
            patch("feclora.deployment.client_runtime.receive_image_set", return_value="/repo/golden-image.manifest.json"),
            patch("feclora.deployment.restore_execution.restore_partition") as restore_partition,
            patch("feclora.deployment.restore_execution.restore_disk") as restore_disk,
        ):
            result = execute_client_image_job(
                make_job("restore", "partition"), connection, self.approval,
                repository="/repo",
            )
        self.assertTrue(result[0])
        restore_partition.assert_called_once()
        self.assertEqual(restore_partition.call_args.args[2], "/dev/vda")
        self.assertEqual(restore_partition.call_args.kwargs["confirmation"], "ERASE /dev/vda")
        restore_disk.assert_not_called()

    def test_clone_uses_plain_tcp_socket_and_local_target_approval(self):
        job = DeploymentJob.from_dict({
            "schema_version": 2, "job_id": JOB_ID, "operation": "clone",
            "image_id": None, "source_device": "/dev/sda", "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56"],
            "network_interface": "enp1s0", "transport": "unicast",
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        })
        with patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device), \
             patch("feclora.deployment.client_runtime.receive_remote_disk",
                   return_value=SimpleNamespace(byte_count=4096, readback_sha256="a" * 64)) as receive:
            result = execute_client_image_job(
                job, FakeSocket(), self.approval,
                                repository="/repo",
            )
        self.assertTrue(result[0])
        self.assertIn("4096 bytes", result[1])
        receive.assert_called_once()
        self.assertEqual(receive.call_args.args[0].__class__, FakeSocket)
        self.assertEqual(receive.call_args.kwargs["target_path"], "/dev/vda")
        self.assertEqual(
            receive.call_args.kwargs["confirmation"],
            "ERASE /dev/vda",
        )

    def test_partition_clone_uses_client_local_partition_approval(self):
        job = DeploymentJob.from_dict({
            "schema_version": 2, "job_id": JOB_ID, "operation": "clone",
            "image_id": None, "source_device": "/dev/sda1", "target_type": "partition",
            "authorized_clients": ["52:54:00:12:34:56"],
            "network_interface": "enp1s0", "transport": "unicast",
            "start_policy": "manual", "expected_clients": None, "start_deadline": None,
        })
        approval = LocalTargetApproval("/dev/vda1", "Partition 1", "ERASE /dev/vda1")
        with patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device), \
             patch("feclora.deployment.client_runtime.receive_remote_disk",
                   return_value=SimpleNamespace(byte_count=2048, readback_sha256="b" * 64)) as receive:
            result = execute_client_image_job(
                job, FakeSocket(), approval,
                repository="/repo",
            )
        self.assertTrue(result[0])
        self.assertIn("remote partition clone verified", result[1])
        self.assertEqual(receive.call_args.kwargs["target_path"], "/dev/vda1")
        self.assertEqual(receive.call_args.kwargs["confirmation"], "ERASE /dev/vda1")

    def test_restore_rejects_wrong_local_confirmation_before_network_read(self):
        connection = FakeSocket()
        wrong = LocalTargetApproval(
            "/dev/vda", "Virtual disk 1",
            "ERASE /dev/vdb",
        )
        with patch("feclora.deployment.client_runtime.os.lstat", return_value=self.block_device):
            with self.assertRaisesRegex(ClientImageRuntimeError, "confirmation required"):
                execute_client_image_job(
                    make_job("restore"), connection, wrong,
                    repository="/repo",
                )
        self.assertEqual(bytes(connection.outgoing), b"")


if __name__ == "__main__":
    unittest.main()
