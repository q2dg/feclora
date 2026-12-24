import unittest
from types import SimpleNamespace

from feclora.storage.disk_bundle_plan import (
    DiskBundlePlanError,
    plan_whole_disk_bundle,
)


def partition(number, start, size):
    return SimpleNamespace(number=number, start_lba=start, size_lba=size)


class DiskBundlePlanTests(unittest.TestCase):
    def test_partclone_partition_and_raw_regions_cover_entire_disk(self):
        segments = plan_whole_disk_bundle(
            100 * 512,
            512,
            [partition(1, 8, 20), partition(2, 40, 10)],
            {1: "ext4", 2: "crypto_LUKS"},
            {"ext4"},
        )
        self.assertEqual(
            [(item.kind, item.start_bytes, item.length_bytes, item.format)
             for item in segments],
            [
                ("raw-range", 0, 8 * 512, "raw"),
                ("partition", 8 * 512, 20 * 512, "partclone"),
                ("raw-range", 28 * 512, 12 * 512, "raw"),
                ("partition", 40 * 512, 10 * 512, "raw"),
                ("raw-range", 50 * 512, 50 * 512, "raw"),
            ],
        )
        self.assertEqual(segments[1].partition_number, 1)
        self.assertEqual(segments[3].filesystem, "crypto_luks")
        self.assertEqual(segments[3].format, "raw")
        self.assertEqual(segments[3].reason.startswith("filesystem"), True)
        self.assertEqual(segments[0].start_bytes, 0)
        self.assertEqual(segments[-1].end_bytes, 100 * 512)

    def test_supported_filesystem_without_binary_falls_back_to_raw(self):
        segments = plan_whole_disk_bundle(
            16 * 512, 512, [partition(1, 0, 16)], {1: "ext4"}, set()
        )
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0].format, "raw")
        self.assertIn("unavailable", segments[0].reason)

    def test_unpartitioned_disk_is_one_raw_range(self):
        segments = plan_whole_disk_bundle(4096, 512, [], {}, set())
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0].kind, "raw-range")
        self.assertEqual(segments[0].length_bytes, 4096)

    def test_rejects_overlapping_or_out_of_bounds_partitions(self):
        with self.assertRaisesRegex(DiskBundlePlanError, "overlap"):
            plan_whole_disk_bundle(
                20 * 512, 512,
                [partition(1, 0, 12), partition(2, 10, 5)], {}, set()
            )
        with self.assertRaisesRegex(DiskBundlePlanError, "exceeds"):
            plan_whole_disk_bundle(
                20 * 512, 512, [partition(1, 10, 11)], {}, set()
            )

    def test_rejects_invalid_disk_geometry(self):
        with self.assertRaisesRegex(DiskBundlePlanError, "positive"):
            plan_whole_disk_bundle(0, 512, [], {}, set())
        with self.assertRaisesRegex(DiskBundlePlanError, "aligned"):
            plan_whole_disk_bundle(4097, 512, [], {}, set())


if __name__ == "__main__":
    unittest.main()
