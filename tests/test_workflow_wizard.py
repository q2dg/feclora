from __future__ import annotations

import unittest

from feclora.workflow_wizard import ProgressiveWizard


class FakeWidget:
    def __init__(self) -> None:
        self.visible = None
        self.sensitive = None
        self.text = ""

    def set_visible(self, value: bool) -> None:
        self.visible = value

    def set_sensitive(self, value: bool) -> None:
        self.sensitive = value

    def set_text(self, value: str) -> None:
        self.text = value


class ProgressiveWizardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.groups = {name: FakeWidget() for name in ("choice", "source", "review", "result")}
        self.status = FakeWidget()
        self.back = FakeWidget()
        self.next = FakeWidget()
        self.wizard = ProgressiveWizard(
            self.groups, self.status, self.back, self.next,
            lambda key: "Step {step} of {total}" if key == "remote_job_wizard_step_counter" else key,
        )
        self.wizard.configure((("choice",), ("source",), ("review", "result")))

    def test_only_current_stage_groups_are_visible(self) -> None:
        self.assertTrue(self.groups["choice"].visible)
        self.assertFalse(self.groups["source"].visible)
        self.assertFalse(self.groups["review"].visible)
        self.assertEqual(self.status.text, "Step 1 of 3")
        self.assertFalse(self.back.sensitive)
        self.assertTrue(self.next.sensitive)

    def test_advance_and_back_share_one_navigation_state(self) -> None:
        self.assertTrue(self.wizard.advance())
        self.assertEqual(self.wizard.step, 1)
        self.assertTrue(self.groups["source"].visible)
        self.assertFalse(self.groups["choice"].visible)
        self.assertTrue(self.wizard.advance())
        self.assertTrue(self.groups["review"].visible)
        self.assertTrue(self.groups["result"].visible)
        self.assertFalse(self.next.visible)
        self.assertFalse(self.wizard.advance())
        self.assertTrue(self.wizard.back())
        self.assertEqual(self.wizard.step, 1)

    def test_validation_blocks_advance_and_preserves_step(self) -> None:
        self.assertFalse(self.wizard.advance(lambda: "Select a source first."))
        self.assertEqual(self.wizard.step, 0)
        self.assertEqual(self.status.text, "Select a source first.")
        self.assertTrue(self.groups["choice"].visible)

    def test_configuration_rejects_unknown_or_empty_stages(self) -> None:
        with self.assertRaises(KeyError):
            self.wizard.configure((("missing",),))
        with self.assertRaises(ValueError):
            self.wizard.configure(((),))


if __name__ == "__main__":
    unittest.main()
