# Feclora gettext catalogs

- `feclora.pot` is the template; PO msgids are stable keys from `ui_catalog.py`.
- English source copy is supplied as extracted comments for translators.
- Each target locale has a separate `.po` file.
- Empty `msgstr` values are intentionally visible as incomplete work; they must never be treated as completed translations or silently replaced by English.
- The current production UI exposes only English, Spanish and Catalan because these are the only complete catalogs. The other 22 catalogs remain translation targets and are deliberately hidden from the language selector until their authored coverage reaches 100%.
- `LANGUAGES` is the 25-locale translation target list; `UI_LANGUAGES` is an explicit production allowlist; add a locale only after its PO file passes the strict completeness/placeholder gate and receives human review.
- `python3 build/export_gettext_catalogs.py --report` reports authored translation coverage.
- `python3 build/export_gettext_catalogs.py --check` is the release gate and must pass for all 25 languages before enabling all target locales.
- Compile validated catalogs with `python3 build/compile_translations.py`.

The gettext runtime is integrated. PO files are authoritative for translator edits; `--write` preserves existing PO entries and uses the Python dictionaries only to seed new entries. The Python dictionaries remain a defensive runtime fallback, not the primary translation backend. The catalogs are still being populated in stages; do not enable another locale until every template key has a non-empty translation and both placeholder validation and the GTK literal-string audit pass.
