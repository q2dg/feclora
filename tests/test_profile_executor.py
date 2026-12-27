import json
import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from feclora.storage.profile_executor import _consume_profile_once, _matching_target, _require_persistent_ledger, main
from feclora.storage.restore_profile import RestoreProfileError


class ProfileConsumptionLedgerTests(unittest.TestCase):
    def test_target_matching_requires_exactly_one_stable_disk_identity(self):
        from feclora.storage.restore_profile import RestoreProfile
        import uuid
        profile = RestoreProfile.from_dict({
            "schema_version": 1,
            "profile_id": str(uuid.UUID("12f7b67b-44e0-4d0b-a0b2-58b3d02c04e7")),
            "name": "Lab restore",
            "image_manifest": "image.manifest.json",
            "target": {"wwn": "wwn-1", "serial": "serial-1", "partuuid": None},
            "target_type": "disk",
            "execution_mode": "interactive",
            "layout_policy": "preserve",
            "verify_after_restore": True,
            "on_success": "none",
            "expires_at": None,
            "single_use": False,
        })
        inventory = {"devices": [
            {"type": "disk", "path": "/dev/sda", "wwn": "wwn-1", "serial": "serial-1"},
            {"type": "part", "path": "/dev/sda1", "wwn": "wwn-1", "serial": "serial-1"},
        ]}
        self.assertEqual(_matching_target(profile, inventory)["path"], "/dev/sda")
        inventory["devices"].append(
            {"type": "disk", "path": "/dev/sdb", "wwn": "wwn-1", "serial": "serial-1"}
        )
        with self.assertRaisesRegex(RestoreProfileError, "exactly one"):
            _matching_target(profile, inventory)

    def test_partition_target_matches_parent_identity_and_partuuid_exactly_once(self):
        from feclora.storage.restore_profile import RestoreProfile
        import uuid
        profile = RestoreProfile.from_dict({
            "schema_version": 1,
            "profile_id": str(uuid.UUID("12f7b67b-44e0-4d0b-a0b2-58b3d02c04e7")),
            "name": "Partition restore",
            "image_manifest": "partition.manifest.json",
            "target": {"wwn": "wwn-1", "serial": "serial-1", "partuuid": "part-uuid-1"},
            "target_type": "partition",
            "execution_mode": "interactive",
            "layout_policy": "preserve",
            "verify_after_restore": True,
            "on_success": "none",
            "expires_at": None,
            "single_use": False,
        })
        inventory = {"devices": [{
            "type": "disk", "path": "/dev/sda", "wwn": "wwn-1", "serial": "serial-1",
            "children": [
                {"type": "part", "path": "/dev/sda1", "partuuid": "part-uuid-1"},
                {"type": "part", "path": "/dev/sda2", "partuuid": "part-uuid-2"},
            ],
        }]}
        target = _matching_target(profile, inventory)
        self.assertEqual(target["path"], "/dev/sda1")
        self.assertEqual(target["parent_path"], "/dev/sda")
        profile.authorize(target)
        inventory["devices"][0]["children"].append(
            {"type": "part", "path": "/dev/sdb1", "partuuid": "part-uuid-1"}
        )
        inventory["devices"].append({
            "type": "disk", "path": "/dev/sdb", "wwn": "wwn-1", "serial": "serial-1",
            "children": [{"type": "part", "path": "/dev/sdb1", "partuuid": "part-uuid-1"}],
        })
        with self.assertRaisesRegex(RestoreProfileError, "exactly one"):
            _matching_target(profile, inventory)

    def test_persistent_ledger_accepts_dedicated_mount(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "audit").mkdir()
            with patch("feclora.storage.profile_executor.shutil.which", return_value="/usr/bin/findmnt"):
                _require_persistent_ledger(
                    Path(directory) / "audit" / "consumed.jsonl",
                    runner=lambda *args, **kwargs: type("Result", (), {"stdout": "ext4 /mnt/restore-media\\n"})(),
                )

    def test_persistent_ledger_rejects_live_overlay_and_root(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "audit").mkdir()
            with patch("feclora.storage.profile_executor.shutil.which", return_value="/usr/bin/findmnt"):
                for output in ("overlay /run/initramfs/live\n", "ext4 /\n"):
                    with self.assertRaisesRegex(RestoreProfileError, "dedicated persistent"):
                        _require_persistent_ledger(
                            Path(directory) / "audit" / "consumed.jsonl",
                            runner=lambda *args, _output=output, **kwargs: type("Result", (), {"stdout": _output})(),
                        )

    def test_consumption_is_durable_and_replay_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "logs" / "consumed.jsonl"
            _consume_profile_once("profile-123", ledger)
            event = json.loads(ledger.read_text(encoding="utf-8"))
            self.assertEqual(event, {"profile_id": "profile-123", "status": "consumed"})
            with self.assertRaisesRegex(RestoreProfileError, "already been consumed"):
                _consume_profile_once("profile-123", ledger)

    def test_partial_consumption_append_rolls_back_without_corrupting_ledger(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "consumed.jsonl"
            _consume_profile_once("profile-123", ledger)
            original = ledger.read_bytes()
            real_write = os.write
            calls = 0

            def partial_then_fail(fd, data):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return real_write(fd, data[:max(1, len(data) // 2)])
                raise OSError(28, "simulated ledger disk full")

            with patch("feclora.storage.profile_executor.os.write", side_effect=partial_then_fail):
                with self.assertRaisesRegex(RestoreProfileError, "simulated ledger disk full"):
                    _consume_profile_once("profile-456", ledger)

            self.assertEqual(ledger.read_bytes(), original)
            _consume_profile_once("profile-456", ledger)
            records = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([item["profile_id"] for item in records], ["profile-123", "profile-456"])

    def test_corrupt_ledger_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "consumed.jsonl"
            ledger.write_text("not-json\n", encoding="utf-8")
            with self.assertRaisesRegex(RestoreProfileError, "corrupt"):
                _consume_profile_once("profile-456", ledger)

    def test_symlink_ledger_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            real = Path(directory) / "real.jsonl"
            link = Path(directory) / "ledger.jsonl"
            real.write_text("", encoding="utf-8")
            link.symlink_to(real)
            with self.assertRaises(RestoreProfileError):
                _consume_profile_once("profile-789", link)



class ProfileExecutorCliTests(unittest.TestCase):
    def test_environment_file_values_are_used_as_cli_defaults(self):
        environment = {
            "FECLORA_PROFILE": "/profiles/restore.json",
            "FECLORA_IMAGE_REPOSITORY": "/mnt/images",
            "FECLORA_CONSUMPTION_LEDGER": "/mnt/audit/consumed.jsonl",
            "FECLORA_OPERATION_LOG": "/mnt/audit/operations.jsonl",
            "FECLORA_AGE_IDENTITY": "/etc/feclora/identity.txt",
        }
        manifest = type("Manifest", (), {"image_id": "image-1"})()
        with patch.dict(os.environ, environment, clear=True), patch(
            "feclora.storage.profile_executor.execute_unattended_restore_profile",
            return_value=manifest,
        ) as execute:
            self.assertEqual(main([]), 0)
        execute.assert_called_once_with(
            "/profiles/restore.json",
            consumption_ledger="/mnt/audit/consumed.jsonl",
            operation_log_path="/mnt/audit/operations.jsonl",
            repository="/mnt/images",
        )

    def test_explicit_cli_arguments_override_environment_defaults(self):
        environment = {
            "FECLORA_PROFILE": "/profiles/from-env.json",
            "FECLORA_CONSUMPTION_LEDGER": "/mnt/audit/from-env.jsonl",
            "FECLORA_OPERATION_LOG": "/mnt/audit/from-env-ops.jsonl",
        }
        manifest = type("Manifest", (), {"image_id": "image-2"})()
        with patch.dict(os.environ, environment, clear=True), patch(
            "feclora.storage.profile_executor.execute_unattended_restore_profile",
            return_value=manifest,
        ) as execute:
            self.assertEqual(main([
                "--profile", "/profiles/explicit.json",
                "--consumption-ledger", "/mnt/audit/explicit.jsonl",
                "--operation-log", "/mnt/audit/explicit-ops.jsonl",
            ]), 0)
        execute.assert_called_once_with(
            "/profiles/explicit.json",
            consumption_ledger="/mnt/audit/explicit.jsonl",
            operation_log_path="/mnt/audit/explicit-ops.jsonl",
            repository="/home/feclora/images",
        )

if __name__ == "__main__":
    unittest.main()


class ProfileExecutorConfirmedTargetTests(unittest.TestCase):
    def test_rejects_target_path_change_before_profile_preflight(self):
        from types import SimpleNamespace
        from feclora.storage.profile_executor import execute_unattended_restore_profile
        from feclora.storage.restore_profile import RestoreProfileError
        profile = SimpleNamespace(
            execution_mode="unattended", layout_policy="preserve",
            single_use=True, verify_after_restore=True, profile_id="12f7b67b-44e0-4d0b-a0b2-58b3d02c04e7",
            target=SimpleNamespace(), image_manifest="golden.manifest.json",
        )
        with patch("feclora.storage.profile_executor.load_restore_profile", return_value=profile), \
             patch("feclora.storage.profile_executor._require_persistent_ledger"), \
             patch("feclora.storage.profile_executor.collect_inventory", return_value={}), \
             patch("feclora.storage.profile_executor._matching_target", return_value={"path": "/dev/sda"}):
            with self.assertRaisesRegex(RestoreProfileError, "differs from the explicitly confirmed"):
                execute_unattended_restore_profile(
                    "/profiles/profile.json",
                    consumption_ledger="/mnt/audit/consumed.jsonl",
                    operation_log_path="/mnt/audit/operations.jsonl",
                    repository="/mnt/images",
                    expected_target_path="/dev/sdb",
                )


class RestoreProfileAPITests(unittest.TestCase):
    def test_partition_profile_execution_uses_shared_partition_target_matcher(self):
        from contextlib import contextmanager
        import stat
        from types import SimpleNamespace
        from feclora.api import _execute_restore_profile_operation

        profile = SimpleNamespace(
            profile_id="12f7b67b-44e0-4d0b-a0b2-58b3d02c04e7",
            image_manifest="partition.manifest.json",
        )
        manifest = SimpleNamespace(artifacts=[SimpleNamespace(encryption="none")])
        restored = SimpleNamespace(image_id="partition-image")

        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            (repository / ".feclora").mkdir()
            manifest_path = repository / "partition.manifest.json"
            manifest_path.write_text("{}", encoding="utf-8")
            audit_stat = SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)

            @contextmanager
            def repository_context(*_args, **_kwargs):
                yield repository

            with patch("feclora.api._device", return_value="/dev/sda1"), \
                 patch("feclora.storage.s3_repository_manager.S3RepositoryManager.list", return_value=[]), \
                 patch("feclora.api._operation_repository_context", repository_context), \
                 patch("feclora.api._persistent_repository"), \
                 patch("feclora.api._restore_profile_directory", return_value=repository / "profiles"), \
                 patch("feclora.storage.restore_profile.load_restore_profile", return_value=profile), \
                 patch("feclora.api.collect_inventory", return_value={"devices": []}), \
                 patch("feclora.api.os.lstat", return_value=audit_stat), \
                 patch("feclora.api._image_manifest", return_value=manifest_path), \
                 patch("feclora.api.ImageManifest.from_json", return_value=manifest), \
                 patch("feclora.storage.profile_executor._matching_target",
                       return_value={"type": "part", "path": "/dev/sda1"}) as match_target, \
                 patch("feclora.storage.profile_executor.execute_unattended_restore_profile",
                       return_value=restored) as execute:
                result = _execute_restore_profile_operation({
                    "profile_id": profile.profile_id,
                    "target": "/dev/sda1",
                    "confirmation": "ERASE /dev/sda1",
                    "repository_id": "images",
                })

        match_target.assert_called_once_with(profile, {"devices": []})
        self.assertEqual(result["target"], "/dev/sda1")
        self.assertTrue(result["verified"])
        self.assertEqual(execute.call_args.kwargs["expected_target_path"], "/dev/sda1")
