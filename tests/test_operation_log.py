import json
import os
import tempfile
from pathlib import Path
import unittest

from feclora.storage.operation_log import OperationLogError, append_event, operation_record


class OperationLogTests(unittest.TestCase):
    def test_partial_append_failure_rolls_back_to_last_valid_event(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "operations.jsonl")
            append_event(path, {"operation_id": "first", "status": "started"})
            original = Path(path).read_bytes()
            real_write = os.write
            calls = 0

            def partial_then_fail(fd, data):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return real_write(fd, data[:max(1, len(data) // 2)])
                raise OSError(28, "simulated operation log disk full")

            with patch("feclora.storage.operation_log.os.write", side_effect=partial_then_fail):
                with self.assertRaisesRegex(OperationLogError, "simulated operation log disk full"):
                    append_event(path, {"operation_id": "second", "status": "started"})

            self.assertEqual(Path(path).read_bytes(), original)
            append_event(path, {"operation_id": "second", "status": "started"})
            events = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]
            self.assertEqual([item["operation_id"] for item in events], ["first", "second"])

    def test_records_started_and_completed_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "logs", "operations.jsonl")
            with operation_record("restore_partition", "/dev/sda1", image_id="image-1", log_path=path):
                pass
            with open(path, encoding="utf-8") as stream:
                events = [json.loads(line) for line in stream]
            self.assertEqual([item["status"] for item in events], ["started", "completed"])
            self.assertEqual(events[0]["operation_id"], events[1]["operation_id"])
            self.assertEqual(events[0]["target"], "/dev/sda1")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_records_progress_and_forces_final_progress_event(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "operations.jsonl")
            with operation_record("capture_disk", "/dev/sda", log_path=path):
                from feclora.storage.operation_log import record_progress
                record_progress(0, 100)
                record_progress(100, 100)
            with open(path, encoding="utf-8") as stream:
                events = [json.loads(line) for line in stream]
            self.assertEqual(
                [item["status"] for item in events],
                ["started", "progress", "progress", "completed"],
            )
            self.assertEqual(events[1]["bytes_done"], 0)
            self.assertEqual(events[2]["bytes_done"], 100)
            self.assertEqual(events[2]["bytes_total"], 100)
            self.assertEqual(events[0]["operation_id"], events[2]["operation_id"])

    def test_operation_events_are_forwarded_to_best_effort_observer(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "operations.jsonl")
            received = []
            with operation_record(
                "restore_disk", "/dev/sda", image_id="image-1",
                log_path=path, event_callback=received.append,
            ):
                from feclora.storage.operation_log import record_progress
                record_progress(10, 100)
            self.assertEqual(
                [event["status"] for event in received],
                ["started", "progress", "completed"],
            )
            self.assertEqual(len({event["operation_id"] for event in received}), 1)

    def test_observer_failure_does_not_break_storage_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "operations.jsonl")
            def broken(_event):
                raise RuntimeError("report transport unavailable")
            with operation_record("restore_disk", "/dev/sda", log_path=path,
                                  event_callback=broken):
                pass
            with open(path, encoding="utf-8") as stream:
                events = [json.loads(line) for line in stream]
            self.assertEqual([event["status"] for event in events],
                             ["started", "completed"])

    def test_progress_outside_an_operation_is_ignored(self):
        from feclora.storage.operation_log import record_progress
        record_progress(10, 100)

    def test_reconciles_unclosed_operation_when_originating_process_is_gone(self):
        from unittest.mock import patch
        from feclora.storage.operation_log import reconcile_interrupted

        events = [
            {"operation_id": "dead", "status": "started", "operation": "restore_disk"},
            {"operation_id": "dead", "status": "progress", "bytes_done": 4096},
            {"operation_id": "done", "status": "started"},
            {"operation_id": "done", "status": "completed"},
        ]
        with patch("feclora.storage.operation_log._operation_process_active", return_value=False):
            result = reconcile_interrupted(events)

        self.assertEqual(result[0]["status"], "interrupted")
        self.assertIn("not resumed", result[0]["recovery_note"])
        self.assertEqual(result[1], events[1])
        self.assertEqual(result[2:], events[2:])

    def test_does_not_mark_live_operation_interrupted(self):
        from unittest.mock import patch
        from feclora.storage.operation_log import reconcile_interrupted

        event = {"operation_id": "live", "status": "started"}
        with patch("feclora.storage.operation_log._operation_process_active", return_value=True):
            self.assertEqual(reconcile_interrupted([event]), [event])

    def test_records_failure_and_error_details(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "operations.jsonl")
            with self.assertRaisesRegex(ValueError, "deliberate"):
                with operation_record("capture_disk", "/dev/sdb", log_path=path):
                    raise ValueError("deliberate failure")
            with open(path, encoding="utf-8") as stream:
                events = [json.loads(line) for line in stream]
            self.assertEqual(events[-1]["status"], "failed")
            self.assertEqual(events[-1]["error_type"], "ValueError")

    def test_records_cancellation(self):
        class RestoreCancelled(RuntimeError):
            pass
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "operations.jsonl")
            with self.assertRaises(RestoreCancelled):
                with operation_record("restore_disk", "/dev/sda", log_path=path):
                    raise RestoreCancelled("operator cancelled")
            with open(path, encoding="utf-8") as stream:
                events = [json.loads(line) for line in stream]
            self.assertEqual(events[-1]["status"], "cancelled")

    def test_rejects_symlink_log_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            real_directory = os.path.join(directory, "real")
            os.mkdir(real_directory)
            linked_directory = os.path.join(directory, "linked")
            os.symlink(real_directory, linked_directory)
            with self.assertRaises(OperationLogError):
                append_event(os.path.join(linked_directory, "operations.jsonl"), {"status": "started"})
            self.assertFalse(os.path.exists(os.path.join(real_directory, "operations.jsonl")))

    def test_rejects_symlink_log_file(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "target")
            link = os.path.join(directory, "operations.jsonl")
            with open(target, "w", encoding="utf-8") as stream:
                stream.write("do not follow")
            os.symlink(target, link)
            with self.assertRaises(OperationLogError):
                append_event(link, {"status": "started"})
            with open(target, encoding="utf-8") as stream:
                self.assertEqual(stream.read(), "do not follow")


if __name__ == "__main__":
    unittest.main()
