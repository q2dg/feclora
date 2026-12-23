# Feclora gettext catalogs

- `feclora.pot` is the template; PO msgids are stable keys from `ui_catalog.py`.
- English source copy is supplied as extracted comments for translators.
- Each target locale has a separate `.po` file.
- Empty `msgstr` values are intentionally visible as incomplete work; they must never be treated as completed translations or silently replaced by English.
- The production UI ships 15 reviewed locales: en, es, ca, gl, eu, fr, de, it, pt, pt_BR, zh_CN, pl, nl, sv and fi. The other 10 catalogs (ar, bg, cs, el, hu, ja, nb_NO, ru, tr and ko) now have complete draft translations but remain hidden pending native-speaker review.
- `LANGUAGES` is the 25-locale translation target list; `UI_LANGUAGES` is the explicit production allowlist. Add a locale only after its PO file passes the strict completeness/placeholder gate and receives human review.
- `python3 build/export_gettext_catalogs.py --report --check` reports coverage and verifies that all 25 catalogs are complete and placeholder-safe; this check does not replace linguistic review.
- Compile validated catalogs with `python3 build/compile_translations.py`.

The gettext runtime is integrated. PO files are authoritative for translator edits; `--write` preserves existing PO entries and uses the Python dictionaries only to seed new entries. The Python dictionaries remain a defensive runtime fallback, not the primary translation backend. The ten newly completed catalogs contain machine-generated draft translations; native-speaker review and correction are required before enabling any of these locales in production. The GTK literal-string audit must also pass.
