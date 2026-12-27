from __future__ import annotations

import ast
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ShellValidationTests(unittest.TestCase):
    def test_test_methods_are_unique_within_each_test_class(self):
        for path in sorted((ROOT / "tests").glob("test_*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                if not isinstance(node, ast.ClassDef):
                    continue
                names = [
                    child.name for child in node.body
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and child.name.startswith("test_")
                ]
                self.assertEqual(
                    len(names), len(set(names)),
                    f"duplicate test methods in {path.relative_to(ROOT)}::{node.name} are silently overwritten",
                )

    def test_validate_checks_each_build_script_individually(self):
        source = (ROOT / "build/validate.sh").read_text(encoding="utf-8")
        self.assertIn(
            'for script in build/*.sh; do\n  bash -n "$script"\ndone',
            source,
        )
        self.assertNotIn("bash -n build/*.sh", source)

    def test_pages_write_permissions_are_limited_to_deploy_job(self):
        workflow = (ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8")
        self.assertIn("permissions:\\n  contents: read\\n\\nconcurrency:", workflow)
        self.assertNotIn("pages: write\\n  id-token: write", workflow)
        build = re.search(r"(?ms)^  build:\\n(.*?)(?=^  deploy:)", workflow)
        deploy = re.search(r"(?ms)^  deploy:\\n(.*)\\Z", workflow)
        self.assertIsNotNone(build)
        self.assertIsNotNone(deploy)
        self.assertIn("    permissions:\\n      contents: read\\n", build.group(1))
        self.assertNotIn("pages: write", build.group(1))
        self.assertNotIn("id-token: write", build.group(1))
        self.assertIn(
            "    permissions:\\n      contents: read\\n      pages: write\\n      id-token: write",
            deploy.group(1),
        )

    def test_graphical_runtime_uses_official_fedora_packages(self):
        kickstart = (ROOT / "build/kickstarts/feclora-live.ks").read_text(encoding="utf-8")
        for package in ("weston", "gtk4", "libadwaita", "python3-gobject", "python3-cairo"):
            self.assertIn(f"\n{package}\n", kickstart)
        self.assertNotIn("FECLORA_WAYLAND_RPM_DIR", (ROOT / "build/build-iso.sh").read_text(encoding="utf-8"))
        self.assertNotIn("wayland-rpms", (ROOT / "build/Makefile").read_text(encoding="utf-8"))
        self.assertFalse((ROOT / "Makefile").exists())

    def test_build_host_dependencies_have_one_source_of_truth(self):
        installer = (ROOT / "build/install-host-deps.sh").read_text(encoding="utf-8")
        self.assertIn("packages=(\n  lorax\n  lorax-lmc-virt\n  qemu-kvm\n  edk2-ovmf\n  xorriso\n  dracut\n  gettext\n)", installer)
        self.assertIn('dnf install -y "${packages[@]}"', installer)
        self.assertNotIn("host-packages.txt", installer)
        self.assertFalse((ROOT / "build/host-packages.txt").exists())

    def test_kickstart_is_owned_by_the_build_tree_and_override_is_preserved(self):
        self.assertTrue((ROOT / "build/kickstarts/feclora-live.ks").is_file())
        self.assertFalse((ROOT / "kickstart").exists())
        for relative in ("build/build-iso.sh", "build/preflight.sh"):
            source = (ROOT / relative).read_text(encoding="utf-8")
            self.assertIn('FECLORA_KS:-${ROOT_DIR}/build/kickstarts/feclora-live.ks', source)
        self.assertIn("FECLORA_KS", (ROOT / "build/build-iso.sh").read_text(encoding="utf-8"))

    def test_privileged_shell_allowlist_matches_python_api_dispatch(self):
        helper = (ROOT / "feclora/data/feclora-api").read_text(encoding="utf-8")
        api = (ROOT / "feclora/api.py").read_text(encoding="utf-8")
        match = re.search(r'case "\$1" in([\s\S]*?)\n\s*\*\)', helper)
        self.assertIsNotNone(match)
        helper_actions = set(re.findall(r"\b[a-z][a-z0-9_]*\b", match.group(1)))
        api_actions = set(re.findall(r'action\s*==\s*["\']([a-z][a-z0-9_]*)["\']', api))
        for group in re.findall(r'action\s+in\s+\{([^}]+)\}', api, flags=re.DOTALL):
            api_actions.update(re.findall(r'["\']([a-z][a-z0-9_]*)["\']', group))
        self.assertEqual(helper_actions, api_actions)

    def test_removed_frontend_audit_uses_real_word_boundaries(self):
        source = (ROOT / "build/check_removed_tui.py").read_text(encoding="utf-8")
        self.assertIn('re.compile(r"\\b" + re.escape(', source)
        self.assertNotIn('re.compile(r"\\\\b" + re.escape(', source)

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
