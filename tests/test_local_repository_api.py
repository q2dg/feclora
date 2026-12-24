from __future__ import annotations

import unittest
from unittest.mock import patch

from feclora.api import APIError, _assert_local_repository_device_separation


class _LocalManager:
    def list(self):
        return [{
            "id": "local-test",
            "device": "/dev/sda2",
            "major_minor": "8:2",
            "uuid": "repo-uuid",
        }]


_INVENTORY = {
    "devices": [{
        "path": "/dev/sda", "type": "disk", "major_minor": "8:0",
        "children": [
            {"path": "/dev/sda1", "type": "partition", "major_minor": "8:1", "children": []},
            {"path": "/dev/sda2", "type": "partition", "major_minor": "8:2", "children": []},
        ],
    }],
}


class LocalRepositorySeparationTests(unittest.TestCase):
    def call(self, path: str, operation: str) -> None:
        with patch("feclora.api._local_repository_manager", return_value=_LocalManager()), \
             patch("feclora.api.collect_inventory", return_value=_INVENTORY):
            _assert_local_repository_device_separation(
                {"repository_id": "local-test"}, path, operation=operation,
            )

    def test_partition_image_can_be_saved_and_restored_on_another_partition_of_same_disk(self):
        self.call("/dev/sda1", "capture_partition")
        self.call("/dev/sda1", "restore_partition")

    def test_partition_capture_or_restore_rejects_repository_partition_itself(self):
        with self.assertRaisesRegex(APIError, "same partition"):
            self.call("/dev/sda2", "capture_partition")
        with self.assertRaisesRegex(APIError, "same partition"):
            self.call("/dev/sda2", "restore_partition")

    def test_whole_disk_capture_or_restore_rejects_repository_on_same_disk(self):
        with self.assertRaisesRegex(APIError, "same physical disk"):
            self.call("/dev/sda", "capture_disk")
        with self.assertRaisesRegex(APIError, "same physical disk"):
            self.call("/dev/sda", "restore_disk")


if __name__ == "__main__":
    unittest.main()
