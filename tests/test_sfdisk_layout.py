import unittest

from feclora.storage.image_manifest import ManifestValidationError
from feclora.storage.sfdisk_layout import parse_sfdisk_dump


class SfdiskLayoutTests(unittest.TestCase):
    def test_parses_gpt_rows_and_quoted_names(self):
        dump = """label: gpt
label-id: 01234567-89ab-cdef-0123-456789abcdef
device: /dev/nvme0n1
unit: sectors
first-lba: 34
last-lba: 999966
sector-size: 512

/dev/nvme0n1p1 : start=        2048, size=      102400, type= C12A7328-F81F-11D2-BA4B-00A0C93EC93B, uuid=11111111-1111-1111-1111-111111111111, name="EFI System Partition", attrs="RequiredPartition"
/dev/nvme0n1p2 : start=      104448, size=      500000, type= 0FC63DAF-8483-4772-8E79-3D69D8477DE4, uuid=22222222-2222-2222-2222-222222222222, name="Linux filesystem"
"""
        entries = parse_sfdisk_dump(dump)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].number, 1)
        self.assertEqual(entries[0].name, "EFI System Partition")
        self.assertEqual(entries[0].flags, ("RequiredPartition",))
        self.assertEqual(entries[1].start_lba, 104448)

    def test_parses_mbr_bootable_flag(self):
        dump = """label: dos
unit: sectors
/dev/sda1 : start=2048, size=4096, type=83, bootable
"""
        entries = parse_sfdisk_dump(dump)
        self.assertEqual(entries[0].flags, ("bootable",))

    def test_empty_partition_table_has_no_entries(self):
        self.assertEqual(parse_sfdisk_dump("label: gpt\nunit: sectors\n"), ())

    def test_rejects_non_sector_units_and_incomplete_rows(self):
        with self.assertRaisesRegex(ManifestValidationError, "unit"):
            parse_sfdisk_dump("unit: cylinders\n/dev/sda1 : start=1, size=2, type=83\n")
        with self.assertRaisesRegex(ManifestValidationError, "lacks"):
            parse_sfdisk_dump("unit: sectors\n/dev/sda1 : start=1, size=2\n")


if __name__ == "__main__":
    unittest.main()
