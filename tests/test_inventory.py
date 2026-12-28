import json
import subprocess
import unittest
from unittest.mock import patch

from feclora.storage.inventory import (
    InventoryError,
    collect_inventory,
    parse_lsblk,
)


SAMPLE = {
    "blockdevices": [
        {
            "name": "/dev/sda",
            "path": "/dev/sda",
            "type": "disk",
            "size": 1000000,
            "maj:min": "8:0",
            "log-sec": 512,
            "ro": False,
            "tran": "sata",
            "hotplug": False,
            "rm": False,
            "model": "Example disk",
            "vendor": "Example",
            "serial": "SERIAL-1",
            "wwn": None,
            "children": [
                {
                    "name": "/dev/sda1",
                    "path": "/dev/sda1",
                    "type": "part",
                    "size": 900000,
                    "maj:min": "8:1",
                    "log-sec": 512,
                    "ro": False,
                    "fstype": "ext4",
                    "label": "root",
                    "uuid": "uuid-1",
                    "partuuid": "partuuid-1",
                    "parttype": "type-guid-1",
                    "partlabel": "root-partition",
                    "start": 2048,
                    "mountpoints": ["/"],
                }
            ],
        }
    ]
}


class ParseInventoryTests(unittest.TestCase):
    def test_normalizes_disk_and_partition(self):
        inventory = parse_lsblk(json.dumps(SAMPLE))
        disk = inventory["devices"][0]
        self.assertEqual(inventory["schema_version"], 1)
        self.assertEqual(disk["path"], "/dev/sda")
        self.assertEqual(disk["size_bytes"], 1000000)
        self.assertEqual(disk["major_minor"], "8:0")
        self.assertEqual(disk["logical_sector_size"], 512)
        self.assertFalse(disk["hotplug"])
        self.assertFalse(disk["removable"])
        self.assertEqual(disk["children"][0]["filesystem"], "ext4")
        self.assertEqual(disk["children"][0]["partuuid"], "partuuid-1")
        self.assertEqual(disk["children"][0]["partition_type_guid"], "type-guid-1")
        self.assertEqual(disk["children"][0]["partition_label"], "root-partition")
        self.assertEqual(disk["children"][0]["start_sector"], 2048)
        self.assertEqual(disk["children"][0]["mountpoints"], ["/"])

    def test_missing_optional_fields_are_safe(self):
        inventory = parse_lsblk('{"blockdevices":[{"name":"loop0","type":"loop"}]}')
        device = inventory["devices"][0]
        self.assertIsNone(device["serial"])
        self.assertEqual(device["mountpoints"], [])
        self.assertEqual(device["children"], [])

    def test_rejects_invalid_json(self):
        with self.assertRaises(InventoryError):
            parse_lsblk("{not-json}")

    def test_rejects_unexpected_document(self):
        with self.assertRaises(InventoryError):
            parse_lsblk('{"devices":[]}')

    @patch("feclora.storage.inventory.shutil.which", side_effect=lambda name: "/usr/bin/lsblk" if name == "lsblk" else None)
    def test_collect_invokes_lsblk_in_query_only_mode(self, _which):
        completed = subprocess.CompletedProcess(
            args=["lsblk"], returncode=0, stdout=json.dumps(SAMPLE), stderr=""
        )
        with patch(
            "feclora.storage.inventory.subprocess.run", return_value=completed
        ) as runner:
            inventory = collect_inventory()
        command = runner.call_args.args[0]
        self.assertIn("--json", command)
        self.assertIn("--bytes", command)
        self.assertIn("--output", command)
        self.assertIn("MAJ:MIN", command[command.index("--output") + 1])
        self.assertIn("LOG-SEC", command[command.index("--output") + 1])
        self.assertIn("PARTUUID", command[command.index("--output") + 1])
        self.assertIn("PARTTYPE", command[command.index("--output") + 1])
        self.assertIn("START", command[command.index("--output") + 1])
        self.assertIn("HOTPLUG", command[command.index("--output") + 1])
        self.assertIn("RM", command[command.index("--output") + 1])
        self.assertNotIn("wipefs", command)
        self.assertEqual(len(inventory["devices"]), 1)
        self.assertIn(inventory["volume_topology"]["status"], {"incomplete", "permission_required"})
        self.assertIn("btrfs_subvolumes", inventory)
        self.assertEqual(inventory["btrfs_subvolumes"]["status"], "unavailable")
        self.assertEqual(inventory["storage_graph"]["schema_version"], 1)
        self.assertTrue(any(node["id"] == "device:/dev/sda" for node in inventory["storage_graph"]["nodes"]))

    @patch("feclora.storage.inventory.shutil.which", return_value="/usr/bin/lsblk")
    def test_reports_lsblk_failure(self, _which):
        error = subprocess.CalledProcessError(1, ["lsblk"], stderr="permission error")
        with patch(
            "feclora.storage.inventory.subprocess.run", side_effect=error
        ):
            with self.assertRaisesRegex(InventoryError, "permission error"):
                collect_inventory()

    def test_disk_compatibility_accepts_equal_or_larger_matching_disks(self):
        from feclora.storage.inventory import assess_disk_compatibility
        source = {"type":"disk", "path":"/dev/sda", "size_bytes":1000, "logical_sector_size":512, "read_only":True, "mountpoints":[], "transport":"sata", "model":"A"}
        target = {"type":"disk", "path":"/dev/sdb", "size_bytes":2000, "logical_sector_size":512, "read_only":False, "mountpoints":[], "transport":"sata", "model":"B"}
        result = assess_disk_compatibility(source, target)
        self.assertTrue(result["compatible"])
        self.assertTrue(any("larger" in warning for warning in result["warnings"]))

    def test_disk_compatibility_blocks_unsafe_geometry_and_target_state(self):
        from feclora.storage.inventory import assess_disk_compatibility
        source = {"type":"disk", "path":"/dev/sda", "size_bytes":2000, "logical_sector_size":512, "mountpoints":[]}
        target = {"type":"disk", "path":"/dev/sdb", "size_bytes":1000, "logical_sector_size":4096, "read_only":True, "mountpoints":["/mnt/data"]}
        result = assess_disk_compatibility(source, target)
        self.assertFalse(result["compatible"])
        self.assertGreaterEqual(len(result["blockers"]), 3)

    def test_disk_compatibility_blocks_same_device(self):
        from feclora.storage.inventory import assess_disk_compatibility
        disk = {"type":"disk", "path":"/dev/sda", "size_bytes":1000, "logical_sector_size":512, "mountpoints":[]}
        self.assertFalse(assess_disk_compatibility(disk, disk)["compatible"])


    def test_internal_disk_requires_positive_bus_and_hotplug_metadata(self):
        from feclora.storage.inventory import is_internal_disk
        base = {"type": "disk", "transport": "sata", "hotplug": False, "removable": False}
        self.assertTrue(is_internal_disk(base))
        self.assertFalse(is_internal_disk({**base, "transport": "usb"}))
        self.assertFalse(is_internal_disk({**base, "removable": True}))
        self.assertFalse(is_internal_disk({**base, "hotplug": True}))
        self.assertFalse(is_internal_disk({**base, "hotplug": None}))
        self.assertFalse(is_internal_disk({"type": "disk", "transport": None, "hotplug": False, "removable": False}))

    def test_unique_internal_disk_selection_rejects_zero_or_multiple(self):
        from feclora.storage.inventory import InventoryError, select_unique_internal_disk
        source = {"type": "disk", "path": "/dev/src", "size_bytes": 1000, "logical_sector_size": 512, "mountpoints": []}
        first = {"type": "disk", "path": "/dev/nvme0n1", "size_bytes": 2000, "logical_sector_size": 512, "mountpoints": [], "read_only": False, "transport": "nvme", "hotplug": False, "removable": False}
        second = {"type": "disk", "path": "/dev/sda", "size_bytes": 2000, "logical_sector_size": 512, "mountpoints": [], "read_only": False, "transport": "sata", "hotplug": False, "removable": False}
        self.assertEqual(select_unique_internal_disk([first], source), first)
        with self.assertRaisesRegex(InventoryError, "found 0"):
            select_unique_internal_disk([], source)
        with self.assertRaisesRegex(InventoryError, "found 2"):
            select_unique_internal_disk([first, second], source)
        usb = {**first, "path": "/dev/sdb", "transport": "usb"}
        self.assertEqual(select_unique_internal_disk([first, usb], source), first)


if __name__ == "__main__":
    unittest.main()
