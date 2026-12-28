from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from feclora.storage import answer_source as source


class AnswerSourceMountTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.root = root / "runtime"
        self.registry = self.root / "mounts"
        self.registry.mkdir(parents=True)
        self.registry.chmod(0o700)
        real_lstat = os.lstat

        def test_lstat(path, *args, **kwargs):
            info = real_lstat(path, *args, **kwargs)
            if str(path).startswith(str(self.registry) + os.sep) and str(path).endswith(".json"):
                return SimpleNamespace(st_mode=info.st_mode, st_uid=0, st_size=info.st_size)
            return info
        self.addCleanup(patch.stopall)
        patch("feclora.storage.answer_source.os.lstat", side_effect=test_lstat).start()
        self.private = patch("feclora.storage.answer_source._private_directory")
        self.private.start()
        self.root_patch = patch.object(source, "ROOT", self.root)
        self.registry_patch = patch.object(source, "REGISTRY", self.registry)
        self.root_patch.start()
        self.registry_patch.start()

    @staticmethod
    def inventory(*, mountpoints=None):
        return {"devices": [{"path": "/dev/sdb1", "type": "part",
                             "mountpoints": mountpoints or [], "children": []}]}

    def test_rejects_non_partition_device_before_mount(self):
        with patch.object(source, "collect_inventory", return_value={"devices": [
            {"path": "/dev/sdb", "type": "disk", "children": []},
        ]}), patch.object(source.subprocess, "run") as run:
            with self.assertRaisesRegex(source.AnswerSourceError, "not exactly one"):
                source.mount_answer_partition("/dev/sdb")
        run.assert_not_called()

    def test_existing_mount_is_registered_but_never_unmounted(self):
        with tempfile.TemporaryDirectory() as mountpoint:
            with patch.object(source, "collect_inventory", return_value=self.inventory(
                mountpoints=[mountpoint]
            )):
                mounted = source.mount_answer_partition("/dev/sdb1")
        self.assertFalse(mounted["owned"])
        with patch.object(source.subprocess, "run") as run:
            result = source.unmount_answer_partition(mounted["mount_token"])
        self.assertEqual(result, {"unmounted": False})
        run.assert_not_called()

    def test_owned_mount_is_released_only_after_source_verification(self):
        with patch.object(source, "collect_inventory", return_value=self.inventory()), patch.object(
            source.subprocess, "run",
            side_effect=[
                SimpleNamespace(stdout=""),
                SimpleNamespace(stdout="/dev/sdb1 ro,nosuid,nodev,noexec\n"),
                SimpleNamespace(stdout="/dev/sdb1\n"),
                SimpleNamespace(stdout=""),
            ],
        ) as run:
            mounted = source.mount_answer_partition("/dev/sdb1")
            self.assertTrue(mounted["owned"])
            result = source.unmount_answer_partition(mounted["mount_token"])
        self.assertEqual(result, {"unmounted": True})
        self.assertEqual(run.call_args_list[-1].args[0][0:2], ["/usr/bin/umount", mounted["mountpoint"]])

    def test_mount_failure_cleans_private_mountpoint(self):
        with patch.object(source, "collect_inventory", return_value=self.inventory()), patch.object(
            source.subprocess, "run", side_effect=OSError("mount unavailable")
        ), patch.object(source.Path, "mkdir", autospec=True), patch.object(source.Path, "rmdir") as rmdir:
            with self.assertRaisesRegex(source.AnswerSourceError, "cannot mount"):
                source.mount_answer_partition("/dev/sdb1")
        rmdir.assert_called_once()

    def test_answer_file_outside_mount_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            mountpoint = Path(directory) / "mounted"
            mountpoint.mkdir()
            outside = Path(directory) / "answer.json"
            outside.write_text("{}", encoding="utf-8")
            source.REGISTRY.mkdir(parents=True, exist_ok=True)
            token = "11111111-1111-4111-8111-111111111111"
            (source.REGISTRY / f"{token}.json").write_text(json.dumps({
                "token": token, "device": "/dev/sdb1",
                "mountpoint": str(mountpoint), "owned": False,
            }), encoding="utf-8")
            (source.REGISTRY / f"{token}.json").chmod(0o600)
            with self.assertRaisesRegex(source.AnswerSourceError, "outside"):
                source.join_local_answer(str(outside), token)

    def test_valid_authorized_answer_joins_the_embedded_coordinator(self):
        with tempfile.TemporaryDirectory() as directory:
            mountpoint = Path(directory)
            answer_path = mountpoint / "answer.json"
            answer_path.write_text("{}", encoding="utf-8")
            source.REGISTRY.mkdir(parents=True, exist_ok=True)
            token = "33333333-3333-4333-8333-333333333333"
            (source.REGISTRY / f"{token}.json").write_text(json.dumps({
                "token": token, "device": "/dev/sdb1",
                "mountpoint": str(mountpoint), "owned": False,
            }), encoding="utf-8")
            (source.REGISTRY / f"{token}.json").chmod(0o600)
            mac = "52:54:00:00:00:01"
            answer = {
                "job_id": "44444444-4444-4444-8444-444444444444",
                "coordinator_address": "192.0.2.10", "coordinator_port": 9555,
                "authorized_clients": [mac],
                "target_bindings": {mac: {"wwn": "disk-wwn", "serial": None, "partuuid": None}},
            }
            with patch("feclora.network.pxe_answer.parse_pxe_answer", return_value=answer), patch(
                "feclora.deployment.runtime_config.load_client_runtime_config",
                return_value=SimpleNamespace(mac_address=mac),
            ), patch(
                "feclora.storage.answer_source.subprocess.run",
                return_value=SimpleNamespace(stdout="/dev/sdb1\n"),
            ), patch(
                "feclora.network.pxe_answer_client._start_shared_deployment_job",
                return_value="feclora-client@job.service",
            ) as start:
                result = source.join_local_answer(str(answer_path), token)
            self.assertTrue(result["started"])
            self.assertEqual(result["job_id"], answer["job_id"])
            submitted = start.call_args.args[0]
            self.assertEqual(submitted["_client_mac"], mac)
            self.assertEqual(submitted["_server_address"], "192.0.2.10")
            self.assertEqual(submitted["_server_port"], 9555)

    def test_explicit_usb_selection_joins_dynamic_pxe_answer_without_mac_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            mountpoint = Path(directory)
            answer_path = mountpoint / "answer.json"
            answer_path.write_text("{}", encoding="utf-8")
            source.REGISTRY.mkdir(parents=True, exist_ok=True)
            token = "55555555-5555-4555-8555-555555555555"
            (source.REGISTRY / f"{token}.json").write_text(json.dumps({
                "token": token, "device": "/dev/sdb1",
                "mountpoint": str(mountpoint), "owned": False,
            }), encoding="utf-8")
            (source.REGISTRY / f"{token}.json").chmod(0o600)
            mac = "52:54:00:00:00:09"
            answer = {
                "job_id": "66666666-6666-4666-8666-666666666666",
                "coordinator_address": "192.0.2.10", "coordinator_port": 9555,
                "boot_method": "pxe", "admission_mode": "unattended",
                "authorized_clients": [], "target_type": "disk",
                "source_size_bytes": 1000000, "logical_sector_size": 512,
            }
            with patch("feclora.network.pxe_answer.parse_pxe_answer", return_value=answer), patch(
                "feclora.deployment.runtime_config.load_client_runtime_config",
                return_value=SimpleNamespace(mac_address=mac),
            ), patch(
                "feclora.storage.answer_source.subprocess.run",
                return_value=SimpleNamespace(stdout="/dev/sdb1\\n"),
            ), patch(
                "feclora.network.pxe_answer_client._start_shared_deployment_job",
                return_value="feclora-client@job.service",
            ) as start:
                result = source.join_local_answer(str(answer_path), token)
            self.assertTrue(result["started"])
            submitted = start.call_args.args[0]
            self.assertEqual(submitted["_client_mac"], mac)
            self.assertEqual(submitted["authorized_clients"], [])

    def test_unauthorized_client_does_not_start_shared_job(self):
        with tempfile.TemporaryDirectory() as directory:
            mountpoint = Path(directory)
            answer_path = mountpoint / "answer.json"
            answer_path.write_text("{}", encoding="utf-8")
            source.REGISTRY.mkdir(parents=True, exist_ok=True)
            token = "22222222-2222-4222-8222-222222222222"
            (source.REGISTRY / f"{token}.json").write_text(json.dumps({
                "token": token, "device": "/dev/sdb1",
                "mountpoint": str(mountpoint), "owned": False,
            }), encoding="utf-8")
            (source.REGISTRY / f"{token}.json").chmod(0o600)
            answer = {
                "coordinator_address": "192.0.2.10", "coordinator_port": 9555,
                "authorized_clients": ["52:54:00:00:00:01"], "target_bindings": {},
            }
            with patch("feclora.network.pxe_answer.parse_pxe_answer", return_value=answer), patch(
                "feclora.deployment.runtime_config.load_client_runtime_config",
                return_value=SimpleNamespace(mac_address="52:54:00:00:00:02"),
            ), patch(
                "feclora.storage.answer_source.subprocess.run",
                return_value=SimpleNamespace(stdout="/dev/sdb1\n"),
            ), patch("feclora.network.pxe_answer_client._start_shared_deployment_job") as start:
                with self.assertRaisesRegex(source.AnswerSourceError, "not selected"):
                    source.join_local_answer(str(answer_path), token)
            start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
