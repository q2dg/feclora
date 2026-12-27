import unittest
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = spec_from_file_location("feclora_docs_validator", ROOT / "build/check_docs.py")
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("could not load documentation validator")
VALIDATOR = module_from_spec(SPEC)
SPEC.loader.exec_module(VALIDATOR)
heading_anchors = VALIDATOR.heading_anchors
source_candidate = VALIDATOR.source_candidate
without_code = VALIDATOR.without_code
check_external_url = VALIDATOR.check_external_url
TRACE_SPEC = spec_from_file_location("feclora_traceability_validator", ROOT / "build/check_feature_traceability.py")
if TRACE_SPEC is None or TRACE_SPEC.loader is None:
    raise RuntimeError("could not load feature traceability validator")
TRACEABILITY = module_from_spec(TRACE_SPEC)
TRACE_SPEC.loader.exec_module(TRACEABILITY)
feature_table_errors = TRACEABILITY.feature_table_errors


class DocumentationValidatorTests(unittest.TestCase):
    def test_whole_disk_guides_document_both_supported_image_formats(self):
        capture = (ROOT / "docs/WHOLE-DISK-CAPTURE.md").read_text(encoding="utf-8")
        restore = (ROOT / "docs/WHOLE-DISK-RESTORE.md").read_text(encoding="utf-8")
        for document in (capture, restore):
            self.assertIn("QCOW2", document)
            self.assertIn("RAW", document)
        self.assertIn("qcow2_disk_capture.capture_qcow2_disk", capture)
        self.assertIn("qemu-img", restore)
        self.assertIn("backing", restore)
        self.assertIn("external data files", restore)

    def test_root_readme_relative_links_resolve_from_repository_root(self):
        target = source_candidate(ROOT / "README.md", "docs/BUILD.md")
        self.assertEqual(target, ROOT / "docs/BUILD.md")
        self.assertTrue(target.is_file())

    def test_external_links_are_not_treated_as_local_paths(self):
        self.assertIsNone(source_candidate(ROOT / "README.md", "https://example.com/docs"))
        self.assertIsNone(source_candidate(ROOT / "README.md", "mailto:maintainer@example.com"))

    @patch.object(VALIDATOR, "urlopen", side_effect=HTTPError("https://example.test/missing", 404, "Not Found", {}, BytesIO()))
    def test_external_http_404_is_reported_as_broken(self, _urlopen):
        self.assertEqual(check_external_url("https://example.test/missing")[0], "broken")

    @patch.object(VALIDATOR, "urlopen", side_effect=HTTPError("https://example.test/unavailable", 503, "Unavailable", {}, BytesIO()))
    def test_external_server_error_is_inconclusive_not_a_broken_link(self, _urlopen):
        self.assertEqual(check_external_url("https://example.test/unavailable")[0], "warning")

    def test_external_http_error_responses_are_closed(self):
        for status in (404, 503):
            body = BytesIO()
            error = HTTPError("https://example.test/error", status, "HTTP error", {}, body)
            with patch.object(VALIDATOR, "urlopen", side_effect=error):
                check_external_url("https://example.test/error")
            self.assertTrue(body.closed)

        head_body = BytesIO()
        get_body = BytesIO()
        head_error = HTTPError("https://example.test/head-disabled", 405, "Method Not Allowed", {}, head_body)
        get_error = HTTPError("https://example.test/missing", 404, "Not Found", {}, get_body)
        with patch.object(VALIDATOR, "urlopen", side_effect=[head_error, get_error]):
            self.assertEqual(check_external_url("https://example.test/missing")[0], "broken")
        self.assertTrue(head_body.closed)
        self.assertTrue(get_body.closed)

    @patch.object(VALIDATOR, "urlopen", side_effect=HTTPError("https://example.test/head-disabled", 405, "Method Not Allowed", {}, BytesIO()))
    def test_external_head_method_rejection_is_not_misclassified_as_404(self, urlopen_mock):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *_args): return False
        urlopen_mock.side_effect = [HTTPError("https://example.test/head-disabled", 405, "Method Not Allowed", {}, BytesIO()), Response()]
        self.assertEqual(check_external_url("https://example.test/head-disabled")[0], "ok")
        self.assertEqual(urlopen_mock.call_count, 2)

    def test_parent_traversal_outside_repository_is_ignored(self):
        self.assertIsNone(source_candidate(ROOT / "README.md", "../../etc/passwd"))

    def test_code_fences_are_excluded_from_documentation_link_scan(self):
        source = "Visible [link](docs/BUILD.md)\n\n```text\n[not a link](missing.md)\n```"
        self.assertEqual(without_code(source).strip(), "Visible [link](docs/BUILD.md)")

    def test_feature_rows_must_remain_in_one_markdown_table(self):
        valid = ["| F01 | first |", "| F02 | second |"]
        split = ["| F01 | first |", "", "| F02 | second |"]
        self.assertEqual(feature_table_errors(valid), [])
        self.assertEqual(len(feature_table_errors(split)), 1)

    def test_duplicate_heading_anchors_are_numbered(self):
        anchors = heading_anchors("# Setup\n\n## Setup\n\n## Setup")
        self.assertEqual(anchors, {"setup", "setup-1", "setup-2"})


if __name__ == "__main__":
    unittest.main()
