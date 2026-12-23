# Feclora gettext catalogs

- `feclora.pot` is the template; PO msgids are stable keys from `ui_catalog.py`.
- English source copy is supplied as extracted comments for translators.
- Each supported locale has a separate `.po` file.
- Empty `msgstr` values are intentionally visible as incomplete work; they must never be treated as completed translations or silently replaced by English.
- `python3 build/export_gettext_catalogs.py --report` reports authored translation coverage.
- `python3 build/export_gettext_catalogs.py --check` is the release gate and must pass for all 25 languages before gettext becomes the production runtime.
- Compile validated catalogs with `python3 build/compile_translations.py`.

The catalogs are being populated from the existing Python dictionaries in stages. Do not mark this migration complete until every catalog has a non-empty translation for every template key and the GTK literal-string audit passes.
