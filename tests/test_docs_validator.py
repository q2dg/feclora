import unittest
from pathlib import Path

from build.check_docs import ROOT, heading_anchors, source_candidate, without_code


class DocumentationValidatorTests(unittest.TestCase):
    def test_root_readme_relative_links_resolve_from_repository_root(self):
        target = source_candidate(ROOT / "README.md", "docs/BUILD.md")
        self.assertEqual(target, ROOT / "docs/BUILD.md")
        self.assertTrue(target.is_file())

    def test_external_links_are_not_treated_as_local_paths(self):
        self.assertIsNone(source_candidate(ROOT / "README.md", "https://example.com/docs"))
        self.assertIsNone(source_candidate(ROOT / "README.md", "mailto:maintainer@example.com"))

    def test_parent_traversal_outside_repository_is_ignored(self):
        self.assertIsNone(source_candidate(ROOT / "README.md", "../../etc/passwd"))

    def test_code_fences_are_excluded_from_documentation_link_scan(self):
        source = "Visible [link](docs/BUILD.md)\\n\\n\`\`\`text\\n[not a link](missing.md)\\n\`\`\`"
        self.assertEqual(without_code(source), "Visible [link](docs/BUILD.md)")

    def test_duplicate_heading_anchors_are_numbered(self):
        anchors = heading_anchors("# Setup\\n\\n## Setup\\n\\n## Setup")
        self.assertEqual(anchors, {"setup", "setup-1", "setup-2"})


if __name__ == "__main__":
    unittest.main()
