from __future__ import annotations

import gettext
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from feclora.ui_catalog import LANGUAGES, TRANSLATION_SOURCES, UI_LANGUAGES


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "export_gettext_catalogs", ROOT / "build/export_gettext_catalogs.py"
)
assert SPEC is not None and SPEC.loader is not None
EXPORTER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(EXPORTER)


class GettextCatalogTests(unittest.TestCase):
    def test_all_25_languages_have_plural_metadata(self):
        self.assertEqual(len(LANGUAGES), 25)
        for _label, language in LANGUAGES:
            with self.subTest(language=language):
                expected = EXPORTER.plural_forms(language)
                self.assertIn("nplurals=", expected)
                catalog = (ROOT / "po" / f"{language}.po").read_text(encoding="utf-8")
                self.assertIn(f"Plural-Forms: {expected}", catalog)

    def test_brazilian_portuguese_uses_one_only_for_singular(self):
        expected = "nplurals=2; plural=(n != 1);"
        self.assertEqual(EXPORTER.plural_forms("pt_BR"), expected)
        catalog = (ROOT / "po" / "pt_BR.po").read_text(encoding="utf-8")
        self.assertIn(f"Plural-Forms: {expected}", catalog)

    def test_source_catalogs_cover_all_supported_languages_without_fallback(self):
        codes = {code for _label, code in LANGUAGES}
        self.assertEqual(set(TRANSLATION_SOURCES), codes)
        self.assertTrue(all(TRANSLATION_SOURCES[code] for code in codes))
        english_keys = set(TRANSLATION_SOURCES["en"])
        self.assertEqual(set(TRANSLATION_SOURCES["es"]), english_keys)
        self.assertEqual(set(TRANSLATION_SOURCES["ca"]), english_keys)
        for code in codes - {"en", "es", "ca"}:
            with self.subTest(language=code):
                self.assertTrue(set(TRANSLATION_SOURCES[code]).issubset(english_keys))
                self.assertNotEqual(TRANSLATION_SOURCES[code], TRANSLATION_SOURCES["en"])

    def test_catalog_exporter_runs_without_pythonpath(self):
        import os

        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        result = subprocess.run(
            [sys.executable, str(ROOT / "build/export_gettext_catalogs.py"), "--report", "--check"],
            cwd=ROOT, env=environment, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_catalog_refresh_preserves_existing_po_translations(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "fr.po"
            path.write_text(
                'msgid ""\nmsgstr ""\n\n'
                'msgid "sample_key"\nmsgstr "Traduction existante"\n',
                encoding="utf-8",
            )
            values = EXPORTER.translation_values(
                "fr", path, {"sample_key": "Seed value", "new_key": "New seed"}
            )
        self.assertEqual(values["sample_key"], "Traduction existante")
        self.assertEqual(values["new_key"], "New seed")

    def test_po_export_round_trips_quotes_and_newlines(self):
        source = {"sample_key": 'A "quoted" value\nwith a second line'}
        rendered = EXPORTER.render_catalog("en", source, {})
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "en.po"
            path.write_text(rendered, encoding="utf-8")
            self.assertEqual(EXPORTER.parse_po(path), source)

    def test_po_parser_accepts_wrapped_msgstr_values(self):
        content = (
            'msgid ""\nmsgstr ""\n\n'
            'msgid "sample_key"\nmsgstr ""\n'
            '"First part "\n"second part"\n'
        )
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "wrapped.po"
            path.write_text(content, encoding="utf-8")
            self.assertEqual(EXPORTER.parse_po(path), {"sample_key": "First part second part"})

    def test_pot_contains_every_source_key_and_current_english_comments(self):
        path = ROOT / "po" / "feclora.pot"
        entries = EXPORTER.parse_po(path)
        english = TRANSLATION_SOURCES["en"]
        self.assertEqual(set(entries), set(english))
        self.assertTrue(all(not value for value in entries.values()))
        template = path.read_text(encoding="utf-8")
        for key, source in english.items():
            expected = (
                f"#. English source: {source.replace(chr(10), ' ')}\n"
                f'msgid "{key}"\nmsgstr ""'
            )
            self.assertIn(expected, template)

    def test_all_25_po_files_contain_the_complete_template_key_set(self):
        expected = set(TRANSLATION_SOURCES["en"])
        self.assertEqual(len(LANGUAGES), 25)
        for _label, language in LANGUAGES:
            with self.subTest(language=language):
                path = ROOT / "po" / f"{language}.po"
                self.assertTrue(path.is_file())
                self.assertIn(f"Language: {language}", path.read_text(encoding="utf-8"))
                self.assertEqual(set(EXPORTER.parse_po(path)), expected)

    @unittest.skipUnless(shutil.which("msgfmt"), "GNU gettext msgfmt is not installed")
    def test_compiled_mo_catalogs_are_loadable_by_the_runtime(self):
        with tempfile.TemporaryDirectory() as temporary:
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "build/compile_translations.py"),
                    "--output-dir",
                    temporary,
                ],
                check=True,
            )
            for _label, language in UI_LANGUAGES:
                with self.subTest(language=language):
                    translation = gettext.translation(
                        "feclora", localedir=temporary, languages=[language], fallback=False
                    )
                    self.assertNotEqual(translation.gettext("first_title"), "first_title")

    def test_shipped_ui_languages_are_a_subset_of_complete_po_catalogs(self):
        english = TRANSLATION_SOURCES["en"]
        complete = {
            code for _label, code in LANGUAGES
            if not EXPORTER.validate_catalog(ROOT / "po" / f"{code}.po", english)
        }
        self.assertTrue({code for _label, code in UI_LANGUAGES}.issubset(complete))

    def test_all_25_catalogs_are_complete(self):
        english = TRANSLATION_SOURCES["en"]
        self.assertEqual(len(LANGUAGES), 25)
        for _label, language in LANGUAGES:
            with self.subTest(language=language):
                errors = EXPORTER.validate_catalog(ROOT / "po" / f"{language}.po", english)
                self.assertEqual(errors, [])

    def test_report_mode_allows_incomplete_catalogs_but_checks_placeholders(self):
        english = {"count_message": "{count} items", "plain": "Ready"}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "fr.po"
            path.write_text(
                'msgid ""\nmsgstr ""\n\n'
                'msgid "count_message"\nmsgstr "Articles"\n\n'
                'msgid "plain"\nmsgstr ""\n',
                encoding="utf-8",
            )
            errors = EXPORTER.validate_catalog(path, english, require_complete=False)
        self.assertTrue(any("placeholder mismatch" in error for error in errors))
        self.assertFalse(any("empty translations" in error for error in errors))

    def test_catalog_validator_rejects_placeholder_mismatch(self):
        english = {"count_message": "{count} items"}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "fr.po"
            path.write_text(
                'msgid ""\nmsgstr ""\n\nmsgid "count_message"\nmsgstr "Articles"\n',
                encoding="utf-8",
            )
            errors = EXPORTER.validate_catalog(path, english)
        self.assertTrue(any("placeholder mismatch" in error for error in errors))

    def test_english_catalog_exports_all_authored_english_keys(self):
        english = TRANSLATION_SOURCES["en"]
        rendered = EXPORTER.render_catalog("en", english, {})
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "en.po"
            path.write_text(rendered, encoding="utf-8")
            parsed = EXPORTER.parse_po(path)
        self.assertEqual(set(parsed), set(english))
        self.assertEqual(parsed, english)


if __name__ == "__main__":
    unittest.main()
