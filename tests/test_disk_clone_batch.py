import unittest
from unittest.mock import Mock

from feclora.storage.disk_clone import DiskCloneCancelled, DiskCloneError
from feclora.storage.disk_clone_batch import (
    DiskCloneBatchError, batch_confirmation, clone_disks,
)


class DiskCloneBatchTests(unittest.TestCase):
    def test_batch_clones_sequentially_with_per_target_confirmation(self):
        calls = []
        def clone(source, target, *, confirmation, progress_callback):
            calls.append((source, target, confirmation))
            progress_callback(50, 100, "copied")
            return 100
        progress = []
        targets = ["/dev/sdb", "/dev/sdc"]
        result = clone_disks(
            "/dev/sda", targets,
            confirmation=batch_confirmation("/dev/sda", targets),
            clone_one=clone,
            progress_callback=lambda *values: progress.append(values),
        )
        self.assertEqual(calls, [
            ("/dev/sda", "/dev/sdb", "ERASE /dev/sdb"),
            ("/dev/sda", "/dev/sdc", "ERASE /dev/sdc"),
        ])
        self.assertEqual([item["status"] for item in result["results"]], ["completed", "completed"])
        self.assertEqual(result["completed_count"], 2)
        self.assertEqual(progress, [(1, 2, 50, 100, "copied"), (2, 2, 50, 100, "copied")])

    def test_rejects_bad_confirmation_before_touching_any_target(self):
        clone = Mock()
        with self.assertRaisesRegex(DiskCloneBatchError, "confirmation"):
            clone_disks("/dev/sda", ["/dev/sdb"], confirmation="yes", clone_one=clone)
        clone.assert_not_called()

    def test_rejects_duplicate_destination_before_touching_any_target(self):
        clone = Mock()
        with self.assertRaisesRegex(DiskCloneBatchError, "unique"):
            clone_disks(
                "/dev/sda", ["/dev/sdb", "/dev/sdb"],
                confirmation="irrelevant", clone_one=clone,
            )
        clone.assert_not_called()

    def test_rejects_source_as_destination(self):
        clone = Mock()
        with self.assertRaisesRegex(DiskCloneBatchError, "source disk"):
            clone_disks(
                "/dev/sda", ["/dev/sdb", "/dev/sda"],
                confirmation="irrelevant", clone_one=clone,
            )
        clone.assert_not_called()

    def test_rejects_empty_or_oversized_target_list(self):
        for targets in ([], [f"/dev/sd{x}" for x in "bcdefghijklmnopqrstuvwxyz0123456789"]):
            with self.subTest(count=len(targets)), self.assertRaises(DiskCloneBatchError):
                clone_disks("/dev/sda", targets, confirmation="irrelevant", clone_one=Mock())

    def test_records_failure_and_continues_to_next_independent_target(self):
        calls = []
        def clone(source, target, *, confirmation, progress_callback):
            calls.append(target)
            if target == "/dev/sdb":
                raise DiskCloneError("target busy")
            return 4096
        targets = ["/dev/sdb", "/dev/sdc"]
        result = clone_disks(
            "/dev/sda", targets,
            confirmation=batch_confirmation("/dev/sda", targets), clone_one=clone,
        )
        self.assertEqual(calls, targets)
        self.assertEqual([item["status"] for item in result["results"]], ["failed", "completed"])
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(result["completed_count"], 1)

    def test_cancellation_stops_remaining_targets_and_marks_them_not_started(self):
        calls = []
        def clone(source, target, *, confirmation, progress_callback):
            calls.append(target)
            if target == "/dev/sdc":
                raise DiskCloneCancelled("operator cancelled")
            return 100
        targets = ["/dev/sdb", "/dev/sdc", "/dev/sdd"]
        result = clone_disks(
            "/dev/sda", targets,
            confirmation=batch_confirmation("/dev/sda", targets), clone_one=clone,
        )
        self.assertEqual(calls, ["/dev/sdb", "/dev/sdc"])
        self.assertEqual(
            [item["status"] for item in result["results"]],
            ["completed", "cancelled", "not_started"],
        )
        self.assertTrue(result["cancelled"])

    def test_confirmation_is_bound_to_source_and_ordered_targets(self):
        phrase = batch_confirmation("/dev/sda", ["/dev/sdb", "/dev/sdc"])
        self.assertEqual(phrase, "CLONE /dev/sda TO /dev/sdb, /dev/sdc")
        with self.assertRaises(DiskCloneBatchError):
            clone_disks(
                "/dev/sda", ["/dev/sdc", "/dev/sdb"],
                confirmation=phrase, clone_one=Mock(),
            )


if __name__ == "__main__":
    unittest.main()
