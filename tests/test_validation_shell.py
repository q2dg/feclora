from __future__ import annotations

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ShellValidationTests(unittest.TestCase):
    def test_validate_checks_each_build_script_individually(self):
        source = (ROOT / "build/validate.sh").read_text(encoding="utf-8")
        self.assertIn(
            'for script in build/*.sh; do\n  bash -n "$script"\ndone',
            source,
        )
        self.assertNotIn("bash -n build/*.sh", source)

    def test_graphical_runtime_uses_official_fedora_packages(self):
        kickstart = (ROOT / "kickstart/feclora-live.ks").read_text(encoding="utf-8")
        for package in ("weston", "gtk4", "libadwaita", "python3-gobject", "python3-cairo"):
            self.assertIn(f"\n{package}\n", kickstart)
        self.assertNotIn("FECLORA_WAYLAND_RPM_DIR", (ROOT / "build/build-iso.sh").read_text(encoding="utf-8"))
        self.assertNotIn("wayland-rpms", (ROOT / "Makefile").read_text(encoding="utf-8"))
        gui_requirements = (ROOT / "requirements-gui.txt").read_text(encoding="utf-8").lower()
        self.assertNotIn("custom fedora", gui_requirements)
        self.assertNotIn("rebuilds", gui_requirements)

    def test_removed_frontend_audit_uses_real_word_boundaries(self):
        source = (ROOT / "build/check_removed_tui.py").read_text(encoding="utf-8")
        self.assertIn('re.compile(r"\\b" + re.escape(TEXTUAL) + r"\\b"', source)
        self.assertNotIn('re.compile(r"\\\\b" + re.escape(TEXTUAL)', source)

    def test_documentation_checker_validates_local_anchors(self):
        source = (ROOT / "build/check_docs.py").read_text(encoding="utf-8")
        self.assertIn("def heading_anchors", source)
        self.assertIn("broken local anchor", source)
        self.assertIn("parsed.fragment", source)

    def test_custom_graphics_rpm_pipeline_is_not_required(self):
        for relative in (
            "build/build-wayland-rpms.sh",
            "build/patch-fedora-wayland-spec.py",
            "build/verify-wayland-rpms.sh",
            "packages/wayland-candidate-runtime.txt",
            "tests/test_wayland_rpm_builder.py",
            "tests/test_wayland_rpm_guard.py",
            "tests/test_wayland_spec_patch.py",
        ):
            self.assertFalse((ROOT / relative).exists(), relative)


if __name__ == "__main__":
    unittest.main()
