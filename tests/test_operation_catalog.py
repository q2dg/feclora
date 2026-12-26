"""Tests for the semantic GTK capture-operation catalogue."""
import unittest
from pathlib import Path

from feclora.operation_families import OPERATION_FAMILIES, family_for_operation, operations_for_family
from feclora.operation_catalog import (
    CAPTURE_OPERATIONS,
    CAPTURE_OPERATION_BY_ID,
    capture_operation_id,
    capture_operation_index,
)


class CaptureOperationCatalogTests(unittest.TestCase):
    def test_operation_ids_are_unique_and_selector_positions_are_stable(self):
        identifiers = [item.operation_id for item in CAPTURE_OPERATIONS]
        self.assertEqual(len(identifiers), len(set(identifiers)))
        for index, identifier in enumerate(identifiers):
            with self.subTest(operation=identifier):
                self.assertEqual(capture_operation_id(index), identifier)
                self.assertEqual(capture_operation_index(identifier), index)
                self.assertIs(CAPTURE_OPERATION_BY_ID[identifier], CAPTURE_OPERATIONS[index])

    def test_invalid_selector_positions_do_not_resolve(self):
        self.assertIsNone(capture_operation_id(-1))
        self.assertIsNone(capture_operation_id(len(CAPTURE_OPERATIONS)))
        self.assertIsNone(capture_operation_id(True))
        self.assertIsNone(capture_operation_id("0"))

    def test_unknown_semantic_id_is_rejected(self):
        with self.assertRaises(KeyError):
            capture_operation_index("unknown-operation")

    def test_every_operation_has_a_translation_key_and_category(self):
        self.assertTrue(all(item.label_key and item.category for item in CAPTURE_OPERATIONS))

    def test_capture_catalog_covers_the_shared_api_operation_catalog(self):
        from feclora.ui_catalog import OPERATIONS
        shared_ids = {action for _label, action in OPERATIONS}
        capture_ids = set(CAPTURE_OPERATION_BY_ID)
        self.assertEqual(capture_ids, shared_ids)

    def test_task_families_partition_the_complete_operation_catalog(self):
        family_ids = [item.family_id for item in OPERATION_FAMILIES]
        self.assertEqual(len(family_ids), len(set(family_ids)))
        grouped = [operation.operation_id for family in OPERATION_FAMILIES
                   for operation in operations_for_family(family.family_id)]
        catalog_ids = [operation.operation_id for operation in CAPTURE_OPERATIONS]
        self.assertEqual(len(grouped), len(set(grouped)))
        self.assertEqual(set(grouped), set(catalog_ids))
        for operation_id in catalog_ids:
            self.assertIn(family_for_operation(operation_id), family_ids)
    def test_primary_families_match_the_operator_workflow_contract(self):
        self.assertEqual(
            [family.family_id for family in OPERATION_FAMILIES],
            ["clone", "image", "restore", "advanced"],
        )
        self.assertEqual(family_for_operation("capture_disk"), "image")
        with self.assertRaises(KeyError):
            family_for_operation("capture_p2v")

    def test_gtk_selector_and_operation_logic_use_semantic_catalog_ids(self):
        source = Path("feclora/gui_gtk.py").read_text(encoding="utf-8")
        self.assertIn(
            "from feclora.operation_catalog import CAPTURE_OPERATIONS",
            source,
        )
        self.assertIn(
            "self.capture_family = Gtk.DropDown.new_from_strings([",
            source,
        )
        self.assertIn("self.capture_operation_ids = [item.operation_id for item in operations]", source)
        self.assertIn("Gtk.DropDown.new_from_strings([self.tr(operation.label_key) for operation in CAPTURE_OPERATIONS]",
            source,
        )
        for method_name in (
            "_update_capture_image_options",
            "_capture_mode_changed",
            "_update_capture_confirmation_hint",
            "_start_disk_capture",
        ):
            start = source.index(f"    def {method_name}(")
            end = source.find("\n    def ", start + 8)
            method = source[start:end if end >= 0 else len(source)]
            self.assertIn("self._selected_capture_operation_id()", method)
            self.assertNotRegex(
                method,
                r"\bkind\s*(?:==|!=|in\s*\{|not\s+in\s*\{)",
            )


if __name__ == "__main__":
    unittest.main()
