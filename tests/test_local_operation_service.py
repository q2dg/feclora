import json
import os
import tempfile
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

from feclora.storage.local_operations import LocalOperationStore
from feclora.storage.local_operation_service import _ProgressForwarder, _cancel_on_sigterm, _diagnostic_category, _safe_operation_result, LocalOperationCancelled, execute, recover_interrupted


class LocalOperationWorkerTests(unittest.TestCase):
    def test_retired_profile_id_is_not_persisted_in_operation_results(self):
        result = _safe_operation_result("restore_disk", {
            "profile_id": "retired-local-profile",
            "image_id": "daily",
        })
        self.assertNotIn("profile_id", result)
        self.assertEqual(result["image_id"], "daily")

    def test_batch_clone_result_preserves_only_bounded_per_target_fields(self):
        result = _safe_operation_result("clone_disk_batch", {
            "source": "/dev/sda",
            "target_count": 2,
            "completed_count": 1,
            "failed_count": 1,
            "cancelled": False,
            "results": [
                {"target": "/dev/sdb", "status": "completed", "bytes_copied": 4096, "secret": "drop"},
                {"target": "/dev/sdc", "status": "failed", "error": "busy" * 100},
                {"target": "/etc/passwd", "status": "completed"},
                {"target": "/dev/sdd", "status": "unknown"},
            ],
        })
        self.assertEqual(result["completed_count"], 1)
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(result["results"][0], {
            "target": "/dev/sdb", "status": "completed", "bytes_copied": 4096,
        })
        self.assertEqual(result["results"][1]["error"], "busy" * 64)
        self.assertEqual(len(result["results"]), 2)

    def test_progress_is_written_to_durable_journal(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            operation_id = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False, 
            })
            store.append(operation_id, "preflight")
            store.append(operation_id, "running")
            forwarder = _ProgressForwarder(store, operation_id)
            payload = json.dumps({
                "event": "progress", "bytes_done": 4096, "bytes_total": 8192,
                "target_index": 2, "target_count": 3, "message": "copying",
            }) + "\n"
            forwarder.write(payload)
            forwarder.flush()
            report = store.status(operation_id)
            self.assertEqual(report["state"], "running")
            self.assertEqual(report["events"][-1]["details"]["bytes_done"], 4096)
            self.assertEqual(report["events"][-1]["details"]["bytes_total"], 8192)
            self.assertEqual(report["events"][-1]["details"]["target_index"], 2)
            self.assertEqual(report["events"][-1]["details"]["target_count"], 3)

    def test_progress_standardizes_phase_and_diagnostic_category(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            operation_id = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False, 
            })
            store.append(operation_id, "preflight")
            store.append(operation_id, "running")
            forwarder = _ProgressForwarder(store, operation_id)
            forwarder.write(json.dumps({
                "event": "progress", "phase": "transferring",
                "diagnostic_category": "network", "bytes_done": 12,
            }) + "\n")
            forwarder.write(json.dumps({
                "event": "progress", "phase": "arbitrary-user-text",
                "diagnostic_category": "secret-value",
            }) + "\n")
            progress = [
                event["details"] for event in store.status(operation_id)["events"]
                if event["state"] == "progress"
            ]
            self.assertEqual(progress[0]["phase"], "transferring")
            self.assertEqual(progress[0]["diagnostic_category"], "network")
            self.assertEqual(progress[1]["phase"], "working")
            self.assertNotIn("diagnostic_category", progress[1])

    def test_operation_default_phase_is_used_when_engine_emits_no_phase(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            operation_id = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False,
            })
            store.append(operation_id, "preflight")
            store.append(operation_id, "running")
            forwarder = _ProgressForwarder(store, operation_id, default_phase="capturing")
            forwarder.write(json.dumps({
                "event": "progress", "bytes_done": 4096, "bytes_total": 8192,
            }) + "\n")
            progress = [
                event["details"] for event in store.status(operation_id)["events"]
                if event["state"] == "progress"
            ]
            self.assertEqual(progress[0]["phase"], "capturing")

    def test_progress_persists_elapsed_time_and_sampled_throughput(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            operation_id = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False, 
            })
            store.append(operation_id, "preflight")
            store.append(operation_id, "running")
            with patch("feclora.storage.local_operation_service.time.monotonic",
                       side_effect=[100.0, 101.0, 103.0]):
                forwarder = _ProgressForwarder(store, operation_id)
                forwarder.write(json.dumps({
                    "event": "progress", "bytes_done": 2048, "bytes_total": 8192,
                }) + "\n")
                forwarder.write(json.dumps({
                    "event": "progress", "bytes_done": 4096, "bytes_total": 8192,
                }) + "\n")
            progress = [
                event for event in store.status(operation_id)["events"]
                if event["state"] == "progress"
            ]
            self.assertEqual(progress[0]["details"]["elapsed_seconds"], 1.0)
            self.assertNotIn("bytes_per_second", progress[0]["details"])
            self.assertEqual(progress[1]["details"]["elapsed_seconds"], 3.0)
            self.assertEqual(progress[1]["details"]["bytes_per_second"], 1024.0)

    def test_progress_counter_reset_does_not_report_negative_throughput(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            operation_id = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False, 
            })
            store.append(operation_id, "preflight")
            store.append(operation_id, "running")
            with patch("feclora.storage.local_operation_service.time.monotonic",
                       side_effect=[100.0, 101.0, 103.0, 105.0]):
                forwarder = _ProgressForwarder(store, operation_id)
                for done in (8192, 1024, 2048):
                    forwarder.write(json.dumps({
                        "event": "progress", "bytes_done": done, "bytes_total": 8192,
                    }) + "\n")
            progress = [
                event for event in store.status(operation_id)["events"]
                if event["state"] == "progress"
            ]
            self.assertNotIn("bytes_per_second", progress[1]["details"])
            self.assertEqual(progress[2]["details"]["bytes_per_second"], 512.0)

    def test_failure_diagnostic_categories_are_bounded_and_non_sensitive(self):
        import errno
        self.assertEqual(_diagnostic_category(PermissionError("denied")), "permission")
        self.assertEqual(_diagnostic_category(OSError(errno.ENOSPC, "disk full")), "capacity")
        self.assertEqual(_diagnostic_category(OSError(errno.ETIMEDOUT, "timeout")), "network")
        self.assertEqual(_diagnostic_category(NotImplementedError("unsupported")), "unsupported")
        self.assertEqual(_diagnostic_category(RuntimeError("private path /secret")), "internal")
        read_failure = RuntimeError("dd failed")
        read_failure.diagnostic_category = "read_error"
        self.assertEqual(_diagnostic_category(read_failure), "read_error")
        invalid = RuntimeError("untrusted category")
        invalid.diagnostic_category = "secret-value"
        self.assertEqual(_diagnostic_category(invalid), "internal")

    def test_sigterm_handler_requests_orderly_worker_cancellation(self):
        with self.assertRaisesRegex(LocalOperationCancelled, "cancellation requested"):
            _cancel_on_sigterm(15, None)

    def test_batch_clone_locks_source_and_every_destination(self):
        import stat
        from pathlib import Path
        from types import SimpleNamespace
        from feclora.storage.local_operation_service import _device_lock_fds
        with tempfile.TemporaryDirectory() as root:
            original_stat = os.stat
            original_lstat = os.lstat
            def fake_lstat(path, *args, **kwargs):
                if str(path) in {str(Path(root) / "runtime"), str(Path(root) / "locks")}:
                    return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)
                return original_lstat(path, *args, **kwargs)
            def fake_stat(path, *args, **kwargs):
                if str(path).startswith("/dev/"):
                    number = {"/dev/sda": 8, "/dev/sdb": 16, "/dev/sdc": 32}[str(path)]
                    return SimpleNamespace(st_mode=stat.S_IFBLK | 0o600, st_rdev=os.makedev(8, number))
                return original_stat(path, *args, **kwargs)
            with (
                patch("feclora.storage.local_operation_service.RUNTIME", Path(root) / "runtime"),
                patch("feclora.storage.local_operation_service.DEVICE_LOCKS", Path(root) / "locks"),
                patch("feclora.storage.local_operation_service.os.stat", side_effect=fake_stat),
                patch("feclora.storage.local_operation_service.os.lstat", side_effect=fake_lstat),
                patch("feclora.storage.local_operation_service.os.open", side_effect=[10, 11, 12]),
                patch("feclora.storage.local_operation_service.os.fstat", return_value=SimpleNamespace(
                    st_mode=stat.S_IFREG | 0o600, st_uid=0,
                )),
                patch("feclora.storage.local_operation_service.fcntl.flock"),
            ):
                fds = _device_lock_fds({
                    "source": "/dev/sda", "targets": ["/dev/sdb", "/dev/sdc"],
                    "confirmation": "CLONE /dev/sda TO /dev/sdb, /dev/sdc",
                })
        self.assertEqual(fds, [10, 11, 12])

    def test_worker_records_cancelled_state_and_partial_restore_warning(self):
        store = Mock()
        store.definition.return_value = {
            "action": "restore_disk",
            "params": {"image_id": "gold", "target": "/dev/sdb", "confirmation": "ERASE /dev/sdb"},
        }
        store.status.side_effect = [{"state": "queued"}, {"state": "running"}]
        with patch("feclora.storage.local_operation_service.os.geteuid", return_value=0), \
             patch("feclora.storage.local_operation_service.LocalOperationStore", return_value=store), \
             patch("feclora.storage.local_operation_service._device_lock_fds", return_value=[]), \
             patch("feclora.api._storage_operation_lock", return_value=nullcontext()), \
             patch("feclora.api._execute_operation", side_effect=LocalOperationCancelled("stop")):
            self.assertEqual(execute("00000000-0000-4000-8000-000000000001"), 0)
        self.assertEqual(store.append.call_args_list[-1].args[1], "cancelled")
        details = store.append.call_args_list[-1].args[2]
        self.assertTrue(details["destination_may_be_partial"])

    def test_partition_capture_worker_consumes_and_forwards_passphrase(self):
        store = Mock()
        store.definition.return_value = {
            "action": "capture_partition",
            "params": {
                "source": "/dev/sda1", "image_id": "root",
                "partition_id": "root", "compression": "zstd",
                "encrypt": True, "encrypt_passphrase": True,
            },
        }
        store.status.return_value = {"state": "queued"}
        with patch("feclora.storage.local_operation_service.os.geteuid", return_value=0), \
             patch("feclora.storage.local_operation_service.LocalOperationStore", return_value=store), \
             patch("feclora.storage.local_operation_service._device_lock_fds", return_value=[]), \
             patch("feclora.api._storage_operation_lock", return_value=nullcontext()), \
             patch("feclora.api._execute_operation", return_value={"image_id": "root"}) as engine, \
             patch("feclora.storage.capture_passphrase.consume", return_value="one-shot secret") as consume, \
             patch("feclora.storage.capture_passphrase.discard") as discard, \
             patch("feclora.storage.local_operation_service._safe_operation_result", return_value={"image_id": "root"}):
            self.assertEqual(execute("00000000-0000-4000-8000-000000000001"), 0)
        consume.assert_called_once_with("00000000-0000-4000-8000-000000000001")
        self.assertEqual(engine.call_args.args[0], "capture_partition")
        self.assertEqual(engine.call_args.args[1]["age_passphrase"], "one-shot secret")
        discard.assert_called_once_with("00000000-0000-4000-8000-000000000001")

    def test_disk_restore_worker_consumes_and_forwards_passphrase(self):
        store = Mock()
        store.definition.return_value = {
            "action": "restore_disk",
            "params": {
                "image_id": "daily", "target": "/dev/sdb",
                "confirmation": "ERASE /dev/sdb", "decrypt_passphrase": True,
            },
        }
        store.status.return_value = {"state": "queued"}
        with patch("feclora.storage.local_operation_service.os.geteuid", return_value=0), \
             patch("feclora.storage.local_operation_service.LocalOperationStore", return_value=store), \
             patch("feclora.storage.local_operation_service._device_lock_fds", return_value=[]), \
             patch("feclora.api._storage_operation_lock", return_value=nullcontext()), \
             patch("feclora.api._execute_operation", return_value={"image_id": "daily"}) as engine, \
             patch("feclora.storage.capture_passphrase.consume", return_value="restore secret") as consume, \
             patch("feclora.storage.capture_passphrase.discard") as discard, \
             patch("feclora.storage.local_operation_service._safe_operation_result", return_value={"image_id": "daily"}):
            self.assertEqual(execute("00000000-0000-4000-8000-000000000001"), 0)
        consume.assert_called_once_with("00000000-0000-4000-8000-000000000001")
        self.assertEqual(engine.call_args.args[0], "restore_disk")
        self.assertEqual(engine.call_args.args[1]["age_passphrase"], "restore secret")
        discard.assert_called_once_with("00000000-0000-4000-8000-000000000001")

    def test_sigterm_during_finalization_records_interrupted_not_cancelled(self):
        store = Mock()
        store.definition.return_value = {
            "action": "capture_disk",
            "params": {"source": "/dev/sda", "image_id": "daily",
                       "compression": "zstd", "encrypt": False},
        }
        store.status.side_effect = [{"state": "queued"}, {"state": "verifying"}]
        def append(_operation_id, state, details=None):
            if state == "completed":
                raise LocalOperationCancelled("stop during finalization")
            return {"state": state, "details": details or {}}
        store.append.side_effect = append
        with patch("feclora.storage.local_operation_service.os.geteuid", return_value=0), \
             patch("feclora.storage.local_operation_service.LocalOperationStore", return_value=store), \
             patch("feclora.storage.local_operation_service._device_lock_fds", return_value=[]), \
             patch("feclora.api._storage_operation_lock", return_value=nullcontext()), \
             patch("feclora.api._execute_operation", return_value={"image_id": "daily"}):
            self.assertEqual(execute("00000000-0000-4000-8000-000000000001"), 0)
        self.assertEqual(store.append.call_args_list[-1].args[1], "interrupted")
        self.assertIn("finalizing", store.append.call_args_list[-1].args[2]["reason"])

    def test_sigterm_during_worker_startup_records_queued_job_cancelled(self):
        store = Mock()
        store.definition.side_effect = LocalOperationCancelled("stop during startup")
        store.status.return_value = {"state": "queued"}
        with (
            patch("feclora.storage.local_operation_service.os.geteuid", return_value=0),
            patch("feclora.storage.local_operation_service.LocalOperationStore", return_value=store),
        ):
            self.assertEqual(execute("00000000-0000-4000-8000-000000000001"), 0)
        self.assertEqual(store.append.call_args.args[1], "cancelled")
        self.assertFalse(store.append.call_args.args[2]["destination_may_be_partial"])

    def test_recovery_continues_after_one_damaged_journal(self):
        store = Mock()
        store.operation_ids.return_value = ["running-job", "damaged-job", "finished-job"]
        store.status.side_effect = [
            {"state": "running"},
            RuntimeError("invalid event hash"),
            {"state": "completed"},
        ]
        with patch("feclora.storage.local_operation_service.os.geteuid", return_value=0), \
             patch("feclora.storage.local_operation_service.LocalOperationStore",
                   return_value=store):
            self.assertEqual(recover_interrupted(), 1)
        store.mark_interrupted.assert_called_once_with("running-job")

    def test_progress_forwarder_ignores_non_progress_output(self):
        with tempfile.TemporaryDirectory() as root:
            store = LocalOperationStore(os.path.join(root, "jobs"))
            operation_id = store.submit("capture_disk", {
                "source": "/dev/sda", "image_id": "daily", "compression": "zstd",
                "encrypt": False, 
            })
            store.append(operation_id, "preflight")
            store.append(operation_id, "running")
            forwarder = _ProgressForwarder(store, operation_id)
            forwarder.write(json.dumps({"event": "started", "operation": "capture_disk"}) + "\n")
            forwarder.flush()
            self.assertEqual(store.status(operation_id)["state"], "running")


if __name__ == "__main__":
    unittest.main()
