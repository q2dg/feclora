import json
import unittest

from feclora.storage.image_manifest import PartitionLayoutEntry
from feclora.storage.partition_inventory import (
    PartitionInventoryError,
    parse_lsblk_partition_inventory,
)


class PartitionInventoryTests(unittest.TestCase):
    def setUp(self):
        self.layout = (
            PartitionLayoutEntry(1, 2048, 4096, "8300"),
            PartitionLayoutEntry(2, 8192, 2048, "8200"),
        )

    def document(self, children):
        return json.dumps({"blockdevices": [{
            "path": "/dev/sda", "type": "disk", "children": children,
        }]})

    def test_matches_each_partition_by_number_and_geometry(self):
        children = [
            {"path": "/dev/sda1", "type": "part", "partn": 1,
             "start": 2048, "size": 4096 * 512, "fstype": "ext4"},
            {"path": "/dev/sda2", "type": "part", "partn": 2,
             "start": 8192, "size": 2048 * 512, "fstype": None},
        ]
        result = parse_lsblk_partition_inventory(self.document(children), self.layout, 512)
        self.assertEqual([item.path for item in result], ["/dev/sda1", "/dev/sda2"])
        self.assertEqual(result[0].filesystem, "ext4")

    def test_rejects_missing_extra_and_duplicate_partitions(self):
        with self.assertRaisesRegex(PartitionInventoryError, "incomplete"):
            parse_lsblk_partition_inventory(self.document([]), self.layout, 512)
        first = {"path": "/dev/sda1", "type": "part", "partn": 1,
                 "start": 2048, "size": 4096 * 512}
        with self.assertRaisesRegex(PartitionInventoryError, "unexpected"):
            parse_lsblk_partition_inventory(self.document([first, {
                "path": "/dev/sda3", "type": "part", "partn": 3,
                "start": 9000, "size": 512,
            }]), self.layout, 512)
        with self.assertRaisesRegex(PartitionInventoryError, "more than once"):
            parse_lsblk_partition_inventory(self.document([first, dict(first)]), self.layout, 512)

    def test_rejects_geometry_mismatch_and_invalid_root(self):
        first = {"path": "/dev/sda1", "type": "part", "partn": 1,
                 "start": 2048, "size": 4096 * 512 + 512}
        with self.assertRaisesRegex(PartitionInventoryError, "geometry differs"):
            parse_lsblk_partition_inventory(self.document([first]), self.layout[:1], 512)
        with self.assertRaisesRegex(PartitionInventoryError, "exactly one"):
            parse_lsblk_partition_inventory(json.dumps({"blockdevices": []}), self.layout, 512)


if __name__ == "__main__":
    unittest.main()
