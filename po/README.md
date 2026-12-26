# Feclora gettext catalogs

- `feclora.pot` is the template; PO msgids are stable keys from `ui_catalog.py`.
- English source copy is supplied as extracted comments for translators.
- Each target locale has a separate `.po` file.
- Empty `msgstr` values are rejected by the completeness gate; every shipped locale must have an explicit non-empty entry for every UI key.
- The production UI exposes all 25 supported locales: en, es, ca, gl, eu, fr, de, it, pt, pt_BR, zh_CN, pl, nl, ko, el, cs, sv, fi, hu, bg, nb_NO, ru, tr, ar and ja. All 25 PO catalogs have complete non-empty entries; translation review can continue without hiding a language from users.
- `LANGUAGES` is the 25-locale supported-language list and `UI_LANGUAGES` exposes that same complete set in the production selector. New locales must pass the strict completeness/placeholder gate before being added.
- `python3 build/export_gettext_catalogs.py --report --check` reports coverage and verifies that all 25 catalogs are complete and placeholder-safe; this check does not replace linguistic review.
- Compile validated catalogs with `python3 build/compile_translations.py`.

The gettext runtime is integrated. PO files are authoritative for translator edits; `--write` preserves existing PO entries and uses the Python dictionaries only to seed new entries. The Python dictionaries remain a defensive runtime fallback, not the primary translation backend. The ten recently completed catalogs contain machine-generated translations that can be refined through native-speaker review. They are `ar`, `ca`, `de`, `eu`, `fr`, `gl`, `it`, `ja`, `pt` and `pt_BR`; they remain selectable, but their linguistic review is still pending. The GTK literal-string audit must also pass.
