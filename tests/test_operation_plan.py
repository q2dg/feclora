"""Tests for safe local operation-plan construction."""
import unittest

from feclora.operation_plan import (
    DESTRUCTIVE_OPERATIONS,
    OperationPlanError,
    build_operation_plan,
    validate_clone_device_compatibility,
    validate_restore_target_compatibility,
)


class OperationPlanTests(unittest.TestCase):
    def test_restore_plan_requires_target_image_and_confirmation(self):
        valid = {
            "image_id": "golden-image",
            "target": "/dev/sdb",
            "confirmation": "ERASE /dev/sdb",
        }
        plan = build_operation_plan("restore_disk", valid)
        self.assertTrue(plan.destructive)
        self.assertEqual(plan.operation_id, "restore_disk")
        self.assertEqual(plan.confirmation_phrase, "ERASE /dev/sdb")
        self.assertEqual(plan.parameters, valid)

    def test_every_destructive_operation_requires_confirmation(self):
        for operation_id in DESTRUCTIVE_OPERATIONS:
            with self.subTest(operation=operation_id):
                with self.assertRaises(OperationPlanError):
                    build_operation_plan(operation_id, {"target": "/dev/sdb"})

    def test_batch_clone_requires_distinct_source_and_unique_targets(self):
        plan = build_operation_plan("clone_disk_batch", {
            "source": "/dev/sda",
            "targets": ["/dev/sdb", "/dev/sdc"],
            "confirmation": "CLONE /dev/sda TO /dev/sdb, /dev/sdc",
        })
        self.assertTrue(plan.destructive)
        self.assertEqual(plan.parameters["targets"], ["/dev/sdb", "/dev/sdc"])
        for targets in ([], ["/dev/sdb", "/dev/sdb"], ["/dev/sda"]):
            with self.subTest(targets=targets), self.assertRaises(OperationPlanError):
                build_operation_plan("clone_disk_batch", {
                    "source": "/dev/sda", "targets": targets, "confirmation": "confirm",
                })

    def test_clone_requires_distinct_source_and_target(self):
        with self.assertRaisesRegex(OperationPlanError, "must differ"):
            build_operation_plan("clone_disk", {
                "source": "/dev/sda",
                "target": "/dev/sda",
                "confirmation": "ERASE /dev/sda",
            })

    def test_clone_requires_source(self):
        with self.assertRaisesRegex(OperationPlanError, "requires a source"):
            build_operation_plan("clone_partition", {
                "target": "/dev/sdb1",
                "confirmation": "ERASE /dev/sdb1 FROM /dev/sda1",
            })


    def test_clone_preflight_requires_distinct_inventory_identity_and_capacity(self):
        source = {"path": "/dev/sda", "major_minor": "8:0", "size_bytes": 1000, "type": "disk"}
        target = {"path": "/dev/sdb", "major_minor": "8:16", "size_bytes": 1200, "type": "disk"}
        validate_clone_device_compatibility(source, [target])
        with self.assertRaisesRegex(OperationPlanError, "same device"):
            validate_clone_device_compatibility(source, [{**target, "major_minor": "8:0"}])
        with self.assertRaisesRegex(OperationPlanError, "smaller"):
            validate_clone_device_compatibility(source, [{**target, "size_bytes": 999}])
        with self.assertRaisesRegex(OperationPlanError, "refresh inventory"):
            validate_clone_device_compatibility(source, [{**target, "major_minor": None}])
        with self.assertRaisesRegex(OperationPlanError, "read-only"):
            validate_clone_device_compatibility(source, [{**target, "read_only": True}])
        with self.assertRaisesRegex(OperationPlanError, "mounted"):
            validate_clone_device_compatibility(source, [{**target, "mountpoints": ["/mnt/data"]}])
        with self.assertRaisesRegex(OperationPlanError, "types must match"):
            validate_clone_device_compatibility(source, [{**target, "type": "part"}])
        with self.assertRaisesRegex(OperationPlanError, "unique physical devices"):
            validate_clone_device_compatibility(source, [
                target, {**target, "path": "/dev/disk/by-id/alias"}
            ])
        with self.assertRaisesRegex(OperationPlanError, "type is unavailable"):
            validate_clone_device_compatibility({**source, "type": None}, [target])

    def test_batch_clone_preflight_checks_every_target(self):
        source = {"path": "/dev/sda", "major_minor": "8:0", "size_bytes": 1000, "type": "disk"}
        first = {"path": "/dev/sdb", "major_minor": "8:16", "size_bytes": 1000, "type": "disk"}
        second = {"path": "/dev/sdc", "major_minor": "8:32", "size_bytes": 1200, "type": "disk"}
        validate_clone_device_compatibility(source, [first, second])
        with self.assertRaisesRegex(OperationPlanError, "smaller"):
            validate_clone_device_compatibility(source, [first, {**second, "size_bytes": 900}])

    def test_restore_preflight_rejects_unsafe_or_undersized_targets(self):
        image = {"source_size_bytes": 1000, "image_type": "disk"}
        target = {"path": "/dev/sdb", "major_minor": "8:16", "type": "disk", "size_bytes": 1200}
        validate_restore_target_compatibility(image, target)
        cases = (
            ({**target, "major_minor": None}, "refresh inventory"),
            ({**target, "read_only": True}, "read-only"),
            ({**target, "mountpoints": ["/mnt/data"]}, "mounted"),
            ({**target, "size_bytes": 999}, "smaller"),
            ({**target, "size_bytes": None}, "capacity is unavailable"),
        )
        for invalid, message in cases:
            with self.subTest(target=invalid), self.assertRaisesRegex(OperationPlanError, message):
                validate_restore_target_compatibility(image, invalid)
        with self.assertRaisesRegex(OperationPlanError, "unverified restore"):
            validate_restore_target_compatibility({"image_type": "disk"}, target)
        with self.assertRaisesRegex(OperationPlanError, "image type"):
            validate_restore_target_compatibility(
                {"source_size_bytes": 1000, "image_type": "partition"}, target
            )

    def test_restore_requires_image_identifier(self):
        with self.assertRaisesRegex(OperationPlanError, "image identifier"):
            build_operation_plan("restore_partition", {
                "target": "/dev/sdb1",
                "confirmation": "ERASE /dev/sdb1",
            })

    def test_recovery_iso_requires_build_confirmation(self):
        with self.assertRaisesRegex(OperationPlanError, "explicit confirmation"):
            build_operation_plan("build_recovery_iso", {"image_id": "golden"})
        plan = build_operation_plan("build_recovery_iso", {
            "image_id": "golden",
            "confirm_build": "BUILD golden",
        })
        self.assertFalse(plan.destructive)
        self.assertEqual(plan.confirmation_phrase, "BUILD golden")

    def test_unknown_operation_and_non_object_parameters_are_rejected(self):
        with self.assertRaises(OperationPlanError):
            build_operation_plan("not-an-operation", {})
        with self.assertRaises(OperationPlanError):
            build_operation_plan("capture_disk", None)

    def test_plan_copies_parameters(self):
        parameters = {"source": "/dev/sda", "image_id": "image-1"}
        plan = build_operation_plan("capture_disk", parameters)
        parameters["image_id"] = "changed"
        self.assertEqual(plan.parameters["image_id"], "image-1")


if __name__ == "__main__":
    unittest.main()
