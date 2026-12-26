import fcntl
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from feclora.storage.local_operations import (
    LocalOperationError, LocalOperationStore, validate_definition,
)

class LocalOperationStoreTests(unittest.TestCase):
    def test_submit_persists_definition_and_queued_event(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            operation_id = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False, 
            })
            status = store.status(operation_id)
            self.assertEqual(status["state"], "queued")
            self.assertEqual(status["events"][0]["sequence"], 1)
            self.assertEqual(store.definition(operation_id)["params"]["source"], "/dev/sda")

    def test_partial_event_append_failure_rolls_back_to_last_valid_record(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            operation_id = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False,
            })
            store.append(operation_id, "preflight")
            journal = Path(store.directory) / f"{operation_id}.jsonl"
            original_size = journal.stat().st_size
            real_write = os.write
            calls = 0

            def partial_then_fail(fd, data):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return real_write(fd, data[:max(1, len(data) // 2)])
                raise OSError(28, "simulated journal disk full")

            with patch("feclora.storage.local_operations.os.write", side_effect=partial_then_fail):
                with self.assertRaisesRegex(LocalOperationError, "simulated journal disk full"):
                    store.append(operation_id, "running")

            self.assertEqual(journal.stat().st_size, original_size)
            status = store.status(operation_id)
            self.assertEqual(status["state"], "preflight")
            self.assertEqual([event["state"] for event in status["events"]], ["queued", "preflight"])

    def test_failed_partial_definition_write_removes_incomplete_job_file(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            operation_id = "00000000-0000-4000-8000-000000000099"
            real_write = os.write
            calls = 0

            def partial_then_fail(fd, data):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return real_write(fd, data[:max(1, len(data) // 2)])
                raise OSError(28, "simulated definition disk full")

            with patch("feclora.storage.local_operations.os.write", side_effect=partial_then_fail):
                with self.assertRaisesRegex(LocalOperationError, "simulated definition disk full"):
                    store.submit("capture_disk", {
                        "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                        "encrypt": False,
                    }, operation_id=operation_id)

            self.assertFalse((Path(store.directory) / f"{operation_id}.json").exists())
            retried = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False,
            }, operation_id=operation_id)
            self.assertEqual(retried, operation_id)
            self.assertEqual(store.status(operation_id)["state"], "queued")

    def test_failed_initial_event_append_removes_uncommitted_submission(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            operation_id = "00000000-0000-4000-8000-000000000098"
            real_write = os.write
            calls = 0

            def definition_succeeds_then_event_fails(fd, data):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return real_write(fd, data)
                if calls == 2:
                    return real_write(fd, data[:max(1, len(data) // 2)])
                raise OSError(28, "simulated initial journal disk full")

            with patch("feclora.storage.local_operations.os.write", side_effect=definition_succeeds_then_event_fails):
                with self.assertRaisesRegex(LocalOperationError, "simulated initial journal disk full"):
                    store.submit("capture_disk", {
                        "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                        "encrypt": False,
                    }, operation_id=operation_id)

            directory = Path(store.directory)
            self.assertFalse((directory / f"{operation_id}.json").exists())
            self.assertFalse((directory / f"{operation_id}.jsonl").exists())
            retried = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False,
            }, operation_id=operation_id)
            self.assertEqual(retried, operation_id)
            self.assertEqual(store.status(operation_id)["state"], "queued")

    def test_submit_retries_after_a_short_definition_write(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            real_write = os.write
            calls = 0

            def short_first_write(fd, data):
                nonlocal calls
                calls += 1
                if calls == 1 and len(data) > 1:
                    return real_write(fd, data[:len(data) // 2])
                return real_write(fd, data)

            with patch("feclora.storage.local_operations.os.write", side_effect=short_first_write):
                operation_id = store.submit("capture_disk", {
                    "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                    "encrypt": False,
                })

            self.assertGreaterEqual(calls, 3)
            self.assertEqual(store.status(operation_id)["state"], "queued")
            self.assertEqual(store.definition(operation_id)["params"]["image_id"], "daily")

    def test_xz_compression_is_valid_for_all_capture_types(self):
        cases = {
            "capture_disk": {
                "source": "/dev/sda", "image_id": "disk-image",
                "compression": "xz", "encrypt": False,
            },
            "capture_partition": {
                "source": "/dev/sda1", "image_id": "partition-image",
                "partition_id": "root", "compression": "xz", "encrypt": False,
            },
            "capture_logical_volume": {
                "source": "/dev/mapper/vg-root", "image_id": "lv-image",
                "compression": "xz", "encrypt": False,
            },
            "capture_stratis_filesystem": {
                "source": "/dev/dm-3", "image_id": "stratis-image",
                "compression": "xz", "encrypt": False,
            },
        }
        for index, (action, params) in enumerate(cases.items(), start=20):
            with self.subTest(action=action):
                validated = validate_definition({
                    "schema_version": 1,
                    "operation_id": f"00000000-0000-4000-8000-{index:012d}",
                    "action": action, "params": params,
                })
                self.assertEqual(validated["params"]["compression"], "xz")

    def test_logical_volume_capture_rejects_unsupported_compression_and_non_boolean_encryption(self):
        params = {
            "source": "/dev/mapper/vg-root", "image_id": "lv-image",
            "compression": "invalid", "encrypt": False,
        }
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000030",
            "action": "capture_logical_volume", "params": params,
        }
        with self.assertRaisesRegex(LocalOperationError, "compression"):
            validate_definition(definition)
        params["compression"] = "zstd"
        params["encrypt"] = "false"
        with self.assertRaisesRegex(LocalOperationError, "encrypt"):
            validate_definition(definition)

    def test_btrfs_subvolume_operations_are_valid_and_path_scoped(self):
        capture = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000071",
            "action": "capture_btrfs_subvolume",
            "params": {
                "source_path": "/mnt/btrfs/root", "image_id": "root-stream",
                "parent_path": "/mnt/btrfs/previous",
            },
        }
        self.assertEqual(validate_definition(capture)["action"], "capture_btrfs_subvolume")
        encoded_capture = {
            **capture,
            "operation_id": "00000000-0000-4000-8000-000000000075",
            "params": {
                "source_path": "/mnt/btrfs/root", "image_id": "root-stream",
                "compression": "zstd", "encrypt": True,
            },
        }
        self.assertEqual(validate_definition(encoded_capture)["params"]["compression"], "zstd")
        full_capture = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000074",
            "action": "capture_btrfs_subvolume",
            "params": {"source_path": "/mnt/btrfs/root", "image_id": "full-stream"},
        }
        self.assertEqual(validate_definition(full_capture)["action"], "capture_btrfs_subvolume")
        receive = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000072",
            "action": "receive_btrfs_subvolume",
            "params": {
                "image_id": "root-stream", "target_directory": "/mnt/restore",
                "parent_path": "/mnt/restore/previous",
            },
        }
        self.assertEqual(validate_definition(receive)["action"], "receive_btrfs_subvolume")

    def test_btrfs_subvolume_operations_reject_relative_or_traversing_paths(self):
        for action, params in (
            ("capture_btrfs_subvolume", {
                "source_path": "../root", "image_id": "root-stream",
            }),
            ("receive_btrfs_subvolume", {
                "image_id": "root-stream", "target_directory": "/mnt/../etc",
            }),
        ):
            with self.subTest(action=action):
                with self.assertRaisesRegex(LocalOperationError, "absolute normalized path"):
                    validate_definition({
                        "schema_version": 1,
                        "operation_id": "00000000-0000-4000-8000-000000000073",
                        "action": action, "params": params,
                    })

    def test_btrfs_subvolume_paths_reject_embedded_nul_bytes(self):
        cases = (
            ("capture_btrfs_subvolume", "source_path"),
            ("capture_btrfs_subvolume", "parent_path"),
            ("receive_btrfs_subvolume", "target_directory"),
            ("receive_btrfs_subvolume", "parent_path"),
        )
        for index, (action, field) in enumerate(cases, start=80):
            with self.subTest(action=action, field=field):
                params = (
                    {"source_path": "/mnt/btrfs/root", "image_id": "nul-path-test"}
                    if action == "capture_btrfs_subvolume"
                    else {"target_directory": "/mnt/restore", "image_id": "nul-path-test"}
                )
                if field == "parent_path":
                    params["parent_path"] = "/mnt/restore/previous"
                params[field] = "/mnt/invalid\x00suffix"
                with self.assertRaisesRegex(LocalOperationError, "absolute normalized path"):
                    validate_definition({
                        "schema_version": 1,
                        "operation_id": f"00000000-0000-4000-8000-{index:012d}",
                        "action": action,
                        "params": params,
                    })

    def test_logical_volume_capture_is_a_valid_durable_operation(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000001",
            "action": "capture_logical_volume",
            "params": {
                "source": "/dev/mapper/vg-root", "image_id": "root-image",
                "compression": "zstd", "encrypt": False, 
            },
        }
        validated = validate_definition(definition)
        self.assertEqual(validated["action"], "capture_logical_volume")
        self.assertEqual(validated["params"]["source"], "/dev/mapper/vg-root")

    def test_ddrescue_finalization_is_a_valid_durable_operation(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000057",
            "action": "finalize_recovery",
            "params": {"job_id": "disk-recovery"},
        }
        validated = validate_definition(definition)
        self.assertEqual(validated["action"], "finalize_recovery")
        self.assertEqual(validated["params"]["job_id"], "disk-recovery")

    def test_ddrescue_recovery_is_a_valid_durable_operation(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000056",
            "action": "recover_disk",
            "params": {
                "source": "/dev/sda", "image_id": "disk-recovery",
                "retry_passes": 3, "resume": False,
            },
        }
        validated = validate_definition(definition)
        self.assertEqual(validated["action"], "recover_disk")
        self.assertEqual(validated["params"]["retry_passes"], 3)
        definition["params"]["retry_passes"] = True
        with self.assertRaisesRegex(LocalOperationError, "retry_passes"):
            validate_definition(definition)

    def test_logical_volume_restore_is_a_valid_durable_operation(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000002",
            "action": "restore_logical_volume",
            "params": {
                "image_id": "root-image", "target": "/dev/mapper/vg-root",
                "confirmation": "ERASE /dev/mapper/vg-root",
            },
        }
        validated = validate_definition(definition)
        self.assertEqual(validated["action"], "restore_logical_volume")
        self.assertEqual(validated["params"]["target"], "/dev/mapper/vg-root")

    def test_recovery_iso_build_is_a_valid_durable_operation(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000003",
            "action": "build_recovery_iso",
            "params": {
                "base_iso_path": "/home/feclora/live.iso",
                "image_id": "golden",
                "target_wwn": "naa.5000c50012345678",
                "target_serial": None,
                "confirm_build": "BUILD golden",
            },
        }
        validated = validate_definition(definition)
        self.assertEqual(validated["action"], "build_recovery_iso")
        self.assertEqual(validated["params"]["image_id"], "golden")

    def test_recovery_iso_build_rejects_unmatched_confirmation_and_unsafe_path(self):
        params = {
            "base_iso_path": "/home/feclora/live.iso", "image_id": "golden",
            "target_wwn": "naa.5000c50012345678", "target_serial": None,
            "confirm_build": "BUILD other",
        }
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000004",
            "action": "build_recovery_iso", "params": params,
        }
        with self.assertRaisesRegex(LocalOperationError, "confirmation"):
            validate_definition(definition)
        params["confirm_build"] = "BUILD golden"
        params["base_iso_path"] = "/tmp/../etc/passwd"
        with self.assertRaisesRegex(LocalOperationError, "normalized"):
            validate_definition(definition)

    def test_shared_deployment_bundle_is_a_valid_durable_operation(self):
        job = {
            "schema_version": 1, "job_id": "00000000-0000-4000-8000-000000000010",
            "operation": "restore", "image_id": "fleet-image", "target_type": "disk",
            "authorized_clients": ["02:00:00:00:00:01", "02:00:00:00:00:02"],
            "network_interface": "enp2s0", "transport": "unicast",
            "start_policy": "automatic", "repository_id": "primary",
            "target_bindings": {
                "02:00:00:00:00:01": {"wwn": "naa.00000001", "serial": "disk-1"},
                "02:00:00:00:00:02": {"wwn": "naa.00000002", "serial": "disk-2"},
            },
            "confirm_destructive": True,
        }
        definition = {
            "schema_version": 1, "operation_id": "00000000-0000-4000-8000-000000000011",
            "action": "build_deployment_bundle",
            "params": {
                "base_iso_path": "/var/tmp/feclora-live.iso",
                "image_id": "fleet-image", "deployment_job": job,
                "bundle_name": "fleet-bundle", "repository_id": "primary",
            },
        }
        validated = validate_definition(definition)
        self.assertEqual(validated["action"], "build_deployment_bundle")
        self.assertEqual(validated["params"]["deployment_job"]["job_id"], job["job_id"])

    def test_shared_deployment_bundle_rejects_job_for_another_repository(self):
        job = {
            "schema_version": 1, "job_id": "00000000-0000-4000-8000-000000000012",
            "operation": "restore", "image_id": "fleet-image", "target_type": "disk",
            "authorized_clients": ["02:00:00:00:00:01", "02:00:00:00:00:02"],
            "network_interface": "enp2s0", "transport": "unicast",
            "start_policy": "automatic", "repository_id": "other",
            "target_bindings": {
                "02:00:00:00:00:01": {"wwn": "naa.00000001", "serial": "disk-1"},
                "02:00:00:00:00:02": {"wwn": "naa.00000002", "serial": "disk-2"},
            },
            "confirm_destructive": True,
        }
        with self.assertRaisesRegex(LocalOperationError, "selected image and repository"):
            validate_definition({
                "schema_version": 1, "operation_id": "00000000-0000-4000-8000-000000000013",
                "action": "build_deployment_bundle",
                "params": {
                    "base_iso_path": "/var/tmp/feclora-live.iso",
                    "image_id": "fleet-image", "deployment_job": job,
                    "bundle_name": "fleet-bundle", "repository_id": "primary",
                },
            })

    def test_events_take_shared_lock_for_consistent_snapshot(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            operation_id = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False,
            })
            from unittest.mock import patch
            with patch("feclora.storage.local_operations.fcntl.flock", wraps=fcntl.flock) as lock:
                store.events(operation_id)
            self.assertTrue(any(call.args[1] == fcntl.LOCK_SH for call in lock.call_args_list))

    def test_enforces_state_machine_and_hash_chain(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            identifier = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False, 
            })
            with self.assertRaisesRegex(LocalOperationError, "invalid operation transition"):
                store.append(identifier, "completed")
            store.append(identifier, "preflight")
            store.append(identifier, "running")
            store.append(identifier, "progress", {"bytes_done": 1024})
            store.append(identifier, "verifying")
            store.append(identifier, "completed")
            self.assertEqual(store.status(identifier)["state"], "completed")

    def test_restart_recovery_marks_job_interrupted_without_replay(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            identifier = store.submit("restore_disk", {
                "image_id": "gold", "target": "/dev/sdb",
                "confirmation": "ERASE /dev/sdb",
            })
            store.append(identifier, "preflight")
            store.append(identifier, "running")
            recovered = store.mark_interrupted(identifier)
            self.assertEqual(recovered["state"], "interrupted")
            self.assertEqual(store.status(identifier)["state"], "interrupted")


    def test_restart_recovery_ignores_progress_event_when_finding_current_state(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            identifier = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily",
                "compression": "zstd", "encrypt": False,
            })
            store.append(identifier, "preflight")
            store.append(identifier, "running")
            store.append(identifier, "progress", {"bytes_done": 4096})
            recovered = store.mark_interrupted(identifier)
            self.assertEqual(recovered["state"], "interrupted")
            self.assertEqual(store.status(identifier)["state"], "interrupted")

    def test_rejects_bad_destructive_confirmation(self):
        with self.assertRaisesRegex(LocalOperationError, "confirmation"):
            validate_definition({
                "schema_version": 1, "operation_id": "00000000-0000-4000-8000-000000000001",
                "action": "restore_disk", "params": {
                    "image_id": "gold", "target": "/dev/sdb", "confirmation": "ERASE /dev/sda",
                },
            })

    def test_partition_clone_requires_confirmation_bound_to_source_and_target(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000031",
            "action": "clone_partition",
            "params": {
                "source": "/dev/sda1", "target": "/dev/sdb1",
                "confirmation": "ERASE /dev/sdb1 FROM /dev/sda1",
            },
        }
        self.assertEqual(validate_definition(definition)["action"], "clone_partition")
        definition["params"]["confirmation"] = "ERASE /dev/sdb1"
        with self.assertRaisesRegex(LocalOperationError, "confirmation"):
            validate_definition(definition)
        definition["params"]["confirmation"] = "ERASE /dev/sdb1 FROM /dev/sdc1"
        with self.assertRaisesRegex(LocalOperationError, "confirmation"):
            validate_definition(definition)

    def test_batch_disk_clone_is_a_valid_durable_operation_with_exact_confirmation(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000099",
            "action": "clone_disk_batch",
            "params": {
                "source": "/dev/sda",
                "targets": ["/dev/sdb", "/dev/sdc"],
                "confirmation": "CLONE /dev/sda TO /dev/sdb, /dev/sdc",
            },
        }
        self.assertEqual(validate_definition(definition)["action"], "clone_disk_batch")
        for invalid_targets in (
            [], ["/dev/sdb", "/dev/sdb"], ["/dev/sda"], ["relative"],
        ):
            invalid = {**definition, "params": {**definition["params"], "targets": invalid_targets}}
            with self.subTest(targets=invalid_targets), self.assertRaises(LocalOperationError):
                validate_definition(invalid)
        invalid = {**definition, "params": {**definition["params"], "confirmation": "yes"}}
        with self.assertRaisesRegex(LocalOperationError, "confirmation"):
            validate_definition(invalid)

    def test_rejects_unknown_fields_and_actions(self):
        payload = {
            "schema_version": 1, "operation_id": "00000000-0000-4000-8000-000000000001",
            "action": "run_shell", "params": {"command": "id"},
        }
        with self.assertRaises(LocalOperationError):
            validate_definition(payload)

    def test_progress_events_do_not_change_logical_state_or_break_transitions(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            identifier = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False, 
            })
            store.append(identifier, "preflight")
            store.append(identifier, "running")
            store.append(identifier, "progress", {"bytes_done": 1024})
            self.assertEqual(store.status(identifier)["state"], "running")
            store.append(identifier, "verifying")
            store.append(identifier, "completed")
            self.assertEqual(store.status(identifier)["state"], "completed")

    def test_running_operation_can_transition_to_cancelled(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            identifier = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False, 
            })
            store.append(identifier, "preflight")
            store.append(identifier, "running")
            store.append(identifier, "cancelled", {
                "reason": "operator requested cancellation",
                "destination_may_be_partial": False,
            })
            report = store.status(identifier)
            self.assertEqual(report["state"], "cancelled")
            self.assertFalse(report["events"][-1]["details"]["destination_may_be_partial"])

    def test_running_destructive_write_records_possible_partial_destination_on_cancel(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            identifier = store.submit("restore_disk", {
                "image_id": "gold", "target": "/dev/sdb",
                "confirmation": "ERASE /dev/sdb",
            })
            store.append(identifier, "preflight")
            store.append(identifier, "running")
            store.append(identifier, "cancelled", {
                "reason": "operator requested cancellation",
                "destination_may_be_partial": True,
            })
            report = store.status(identifier)
            self.assertEqual(report["state"], "cancelled")
            self.assertTrue(report["events"][-1]["details"]["destination_may_be_partial"])

    def test_list_returns_most_recent_jobs_by_event_time_not_uuid(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            params = {"source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                      "encrypt": False}
            older_id = "ffffffff-ffff-4fff-8fff-ffffffffffff"
            newer_id = "00000000-0000-4000-8000-000000000001"
            with patch("feclora.storage.local_operations._timestamp",
                       side_effect=["2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"]):
                store.submit("capture_disk", params, operation_id=older_id)
                store.submit("capture_disk", params, operation_id=newer_id)
            reports = store.list(limit=1)
            self.assertEqual([item["operation_id"] for item in reports], [newer_id])

    def test_list_with_errors_keeps_healthy_jobs_and_reports_corrupt_journals(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            params = {
                "source": "/dev/sda", "image_id": "daily",
                "compression": "zstd", "encrypt": False,
            }
            healthy_id = "00000000-0000-4000-8000-000000000001"
            corrupt_id = "ffffffff-ffff-4fff-8fff-ffffffffffff"
            store.submit("capture_disk", params, operation_id=healthy_id)
            store.submit("capture_disk", params, operation_id=corrupt_id)
            journal = Path(root) / "jobs" / f"{corrupt_id}.jsonl"
            journal.write_text("{corrupt journal}\\n", encoding="utf-8")
            reports, errors = store.list_with_errors()
            self.assertEqual([item["operation_id"] for item in reports], [healthy_id])
            self.assertEqual(errors, [{
                "operation_id": corrupt_id,
                "diagnostic_category": "integrity",
            }])
            # The strict API remains strict for callers that need complete integrity.
            with self.assertRaises(LocalOperationError):
                store.list()

    def test_list_returns_durable_operation_status(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            identifier = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False, 
            })
            reports = store.list()
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0]["operation_id"], identifier)
            self.assertEqual(reports[0]["state"], "queued")
            all_reports = store.list_all()
            self.assertEqual([item["operation_id"] for item in all_reports], [identifier])

    def test_list_all_includes_jobs_older_than_recent_history_limit(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            params = {"source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                      "encrypt": False}
            for _ in range(501):
                store.submit("capture_disk", params)
            self.assertEqual(len(store.list(limit=500)), 500)
            self.assertEqual(len(store.list_all()), 501)

    def test_duplicate_submission_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            identifier = "00000000-0000-4000-8000-000000000001"
            params = {"source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                      "encrypt": False}
            store.submit("capture_disk", params, operation_id=identifier)
            with self.assertRaisesRegex(LocalOperationError, "already exists"):
                store.submit("capture_disk", params, operation_id=identifier)
    def test_stratis_filesystem_restore_is_a_valid_durable_operation(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000055",
            "action": "restore_stratis_filesystem",
            "params": {
                "image_id": "stratis-image", "target": "/dev/dm-9",
                "confirmation": "ERASE /dev/dm-9",
            },
        }
        validated = validate_definition(definition)
        self.assertEqual(validated["action"], "restore_stratis_filesystem")
        self.assertEqual(validated["params"]["target"], "/dev/dm-9")


if __name__ == "__main__":
    unittest.main()


class QCOW2LocalOperationSchemaTests(unittest.TestCase):
    def test_whole_disk_capture_accepts_qcow2_without_extra_compression_or_encryption(self):
        import uuid
        definition = {
            "schema_version": 1, "operation_id": str(uuid.uuid4()),
            "action": "capture_disk",
            "params": {
                "source": "/dev/sda", "image_id": "qcow2-disk",
                "image_format": "qcow2", "compression": "none", "encrypt": False,
            },
        }
        self.assertEqual(validate_definition(definition)["params"]["image_format"], "qcow2")

    def test_qcow2_capture_rejects_separate_compression_but_accepts_age_encryption(self):
        import uuid
        base = {
            "schema_version": 1, "operation_id": str(uuid.uuid4()),
            "action": "capture_disk",
            "params": {
                "source": "/dev/sda", "image_id": "qcow2-disk",
                "image_format": "qcow2", "compression": "none", "encrypt": False,
            },
        }
        for changes in ({"compression": "gzip"}, {"image_format": []}):
            with self.subTest(changes=changes):
                invalid = dict(base)
                invalid["operation_id"] = str(uuid.uuid4())
                invalid["params"] = {**base["params"], **changes}
                with self.assertRaises(LocalOperationError):
                    validate_definition(invalid)
        encrypted = dict(base)
        encrypted["operation_id"] = str(uuid.uuid4())
        encrypted["params"] = {**base["params"], "encrypt": True}
        self.assertTrue(validate_definition(encrypted)["params"]["encrypt"])


class PartitionCapturePassphraseSchemaTests(unittest.TestCase):
    def test_partition_capture_accepts_optional_passphrase_encryption(self):
        import uuid
        definition = {
            "schema_version": 1, "operation_id": str(uuid.uuid4()),
            "action": "capture_partition",
            "params": {
                "source": "/dev/sda1", "image_id": "root-partition",
                "partition_id": "root", "compression": "zstd",
                "encrypt": True, "encrypt_passphrase": True,
            },
        }
        validated = validate_definition(definition)
        self.assertTrue(validated["params"]["encrypt_passphrase"])

    def test_partition_capture_allows_recipient_or_no_encryption_without_passphrase_field(self):
        import uuid
        for encrypt in (False, True):
            definition = {
                "schema_version": 1, "operation_id": str(uuid.uuid4()),
                "action": "capture_partition",
                "params": {
                    "source": "/dev/sda1", "image_id": "root-partition",
                    "partition_id": "root", "compression": "zstd",
                    "encrypt": encrypt,
                },
            }
            self.assertEqual(validate_definition(definition)["params"]["encrypt"], encrypt)

    def test_partition_capture_has_one_format_and_rejects_format_overrides(self):
        import uuid
        params = {
            "source": "/dev/sda1", "image_id": "root-partition",
            "partition_id": "root", "compression": "none", "encrypt": False,
        }
        definition = {
            "schema_version": 1, "operation_id": str(uuid.uuid4()),
            "action": "capture_partition", "params": params,
        }
        self.assertEqual(validate_definition(definition)["params"], params)
        for image_format in ("raw", "qcow2", "bundle"):
            invalid = dict(definition)
            invalid["operation_id"] = str(uuid.uuid4())
            invalid["params"] = {**params, "image_format": image_format}
            with self.subTest(image_format=image_format):
                with self.assertRaises(LocalOperationError):
                    validate_definition(invalid)

    def test_disk_capture_rejects_selectable_raw_format(self):
        import uuid
        definition = {
            "schema_version": 1, "operation_id": str(uuid.uuid4()),
            "action": "capture_disk",
            "params": {
                "source": "/dev/sda", "image_id": "disk-image",
                "image_format": "raw", "compression": "none", "encrypt": False,
            },
        }
        with self.assertRaises(LocalOperationError):
            validate_definition(definition)

    def test_partition_capture_rejects_passphrase_toggle_without_encryption(self):
        import uuid
        definition = {
            "schema_version": 1, "operation_id": str(uuid.uuid4()),
            "action": "capture_partition",
            "params": {
                "source": "/dev/sda1", "image_id": "root-partition",
                "partition_id": "root", "compression": "zstd",
                "encrypt": False, "encrypt_passphrase": True,
            },
        }
        with self.assertRaisesRegex(LocalOperationError, "requires encrypt=true"):
            validate_definition(definition)


class LegacyP2VOperationRemovalTests(unittest.TestCase):
    def test_legacy_capture_p2v_is_not_a_supported_local_operation(self):
        import uuid
        definition = {
            "schema_version": 1,
            "operation_id": str(uuid.uuid4()),
            "action": "capture_p2v",
            "params": {"source": "/dev/sda", "image_id": "vm-disk"},
        }
        with self.assertRaises(LocalOperationError):
            validate_definition(definition)


class ProportionalRestoreOperationValidationTests(unittest.TestCase):
    def test_proportional_restore_requires_distinct_stable_disk_identities(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000091",
            "action": "restore_proportional_disk",
            "params": {
                "image_id": "golden", "source": "/dev/sda", "target": "/dev/sdb",
                "source_major_minor": "8:0", "target_major_minor": "8:16",
                "confirmation": "ERASE /dev/sdb",
            },
        }
        self.assertEqual(validate_definition(definition)["action"], "restore_proportional_disk")
        definition["params"]["target_major_minor"] = "8:0"
        with self.assertRaisesRegex(LocalOperationError, "different physical disks"):
            validate_definition(definition)

    def test_proportional_restore_rejects_missing_kernel_identity(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000092",
            "action": "restore_proportional_disk",
            "params": {
                "image_id": "golden", "source": "/dev/sda", "target": "/dev/sdb",
                "source_major_minor": "8:0", "target_major_minor": "",
                "confirmation": "ERASE /dev/sdb",
            },
        }
        with self.assertRaisesRegex(LocalOperationError, "major:minor"):
            validate_definition(definition)


class RestoreProfileExecutionOperationTests(unittest.TestCase):
    def test_profile_execution_requires_repository_and_typed_confirmation(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000093",
            "action": "execute_restore_profile",
            "params": {
                "profile_id": "12f7b67b-44e0-4d0b-a0b2-58b3d02c04e7",
                "target": "/dev/sdb", "confirmation": "ERASE /dev/sdb",
                "repository_id": "backup",
            },
        }
        self.assertEqual(validate_definition(definition)["action"], "execute_restore_profile")
        definition["params"]["confirmation"] = "yes"
        with self.assertRaisesRegex(LocalOperationError, "confirmation"):
            validate_definition(definition)
        definition["params"]["confirmation"] = "ERASE /dev/sdb"
        del definition["params"]["repository_id"]
        with self.assertRaisesRegex(LocalOperationError, "persistent filesystem repository"):
            validate_definition(definition)


class RestorePassphraseOperationValidationTests(unittest.TestCase):
    def test_restore_passphrase_flag_is_optional_and_boolean(self):
        definition = {
            "schema_version": 1,
            "operation_id": "00000000-0000-4000-8000-000000000094",
            "action": "restore_disk",
            "params": {
                "image_id": "daily", "target": "/dev/sdb",
                "confirmation": "ERASE /dev/sdb",
            },
        }
        self.assertEqual(validate_definition(definition)["action"], "restore_disk")
        definition["params"]["decrypt_passphrase"] = True
        self.assertTrue(validate_definition(definition)["params"]["decrypt_passphrase"])
        definition["params"]["decrypt_passphrase"] = "yes"
        with self.assertRaisesRegex(LocalOperationError, "decrypt_passphrase must be boolean"):
            validate_definition(definition)
