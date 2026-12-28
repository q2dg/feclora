#!/usr/bin/env python3
"""Export and validate Feclora gettext catalogs.

PO msgids are stable ui_catalog keys. English source copy is kept in translator
comments, so changing a translation does not change application lookup keys.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from string import Formatter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from feclora.ui_catalog import LANGUAGES, TRANSLATION_SOURCES  # noqa: E402

PLURAL_FORMS = {
    # French treats zero as singular; Brazilian Portuguese uses n != 1.
    "fr": "nplurals=2; plural=(n > 1);",
    "pt_BR": "nplurals=2; plural=(n != 1);",
    "ar": "nplurals=6; plural=(n==0 ? 0 : n==1 ? 1 : n==2 ? 2 : n%100>=3 && n%100<=10 ? 3 : n%100>=11 && n%100<=99 ? 4 : 5);",
    "cs": "nplurals=3; plural=(n==1) ? 0 : (n>=2 && n<=4) ? 1 : 2;",
    "pl": "nplurals=3; plural=(n==1) ? 0 : (n%10>=2 && n%10<=4 && (n%100<12 || n%100>14)) ? 1 : 2;",
    "ru": "nplurals=3; plural=(n%10==1 && n%100!=11) ? 0 : (n%10>=2 && n%10<=4 && (n%100<12 || n%100>14)) ? 1 : 2;",
}
SINGULAR_TWO = {"en", "es", "ca", "gl", "eu", "fr", "de", "it", "pt", "pt_BR", "nl", "el", "sv", "fi", "hu", "bg", "nb_NO"}
SINGULAR_ONE = {"zh_CN", "ko", "tr", "ja"}


def quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def plural_forms(language: str) -> str:
    if language in PLURAL_FORMS:
        return PLURAL_FORMS[language]
    if language in SINGULAR_ONE:
        return "nplurals=1; plural=0;"
    if language in SINGULAR_TWO:
        return "nplurals=2; plural=(n != 1);"
    raise ValueError(f"No plural rule registered for {language}")


def header(language: str, template: bool = False) -> str:
    fields = [
        "Project-Id-Version: Feclora",
        "MIME-Version: 1.0",
        "Content-Type: text/plain; charset=UTF-8",
        "Content-Transfer-Encoding: 8bit",
    ]
    if not template:
        fields.insert(0, f"Language: {language}")
        fields.append(f"Plural-Forms: {plural_forms(language)}")
    return "\n".join(fields) + "\n"


def render_catalog(
    language: str, english: dict[str, str], translated: dict[str, str], template: bool = False
) -> str:
    lines = [
        '# Feclora GTK operator interface translations.',
        '# msgid values are stable keys; English source text is in extracted comments.',
        'msgid ""',
        'msgstr ' + quote(header(language, template=template)),
        '',
    ]
    for key in sorted(english):
        source = english[key]
        value = "" if template else (source if language == "en" else translated.get(key, ""))
        lines.extend([
            '#. English source: ' + source.replace("\n", " "),
            'msgid ' + quote(key),
            'msgstr ' + quote(value),
            '',
        ])
    return "\n".join(lines)


def parse_po(path: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    current = None
    active = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            current = None
            active = None
            continue
        if line.startswith("#"):
            continue
        if line.startswith("msgid "):
            current = json.loads(line[6:])
            active = "msgid"
            continue
        if line.startswith("msgstr "):
            value = json.loads(line[7:])
            if current is not None and current:
                entries[current] = value
            active = "msgstr"
            continue
        if line.startswith('"') and active == "msgid":
            current = (current or "") + json.loads(line)
            continue
        if line.startswith('"') and active == "msgstr":
            if current:
                entries[current] = entries.get(current, "") + json.loads(line)
            continue
    return entries


def translation_values(language: str, path: Path, english: dict[str, str]) -> dict[str, str]:
    """Merge existing PO translations over dictionary seeds without overwriting translators."""
    if language == "en":
        return dict(english)
    # New UI keys use the English source until a locale translation is authored.
    # Locale seeds and existing PO entries always take precedence.
    values = dict(english)
    values.update(TRANSLATION_SOURCES.get(language, {}))
    if path.is_file():
        # Existing PO entries remain authoritative, including intentionally empty
        # values; only keys absent from the PO use the English source fallback.
        values.update(parse_po(path))
    return values


def validate_catalog(
    path: Path, english: dict[str, str], *, require_complete: bool = True
) -> list[str]:
    if not path.is_file():
        return [f"missing catalog: {path.name}"]
    entries = parse_po(path)
    keys = set(english)
    errors = []
    missing = keys - set(entries)
    extra = set(entries) - keys
    empty = sorted(key for key in keys if not entries.get(key, "").strip())
    if missing:
        errors.append(f"{path.name}: {len(missing)} missing msgids")
    if extra:
        errors.append(f"{path.name}: {len(extra)} unknown msgids")
    if empty and require_complete:
        errors.append(f"{path.name}: {len(empty)} empty translations (first: {', '.join(empty[:8])})")
    for key in sorted(keys & set(entries)):
        translated = entries[key]
        if not translated.strip():
            continue
        try:
            expected_fields = Counter(
                field for _literal, field, _format, _conversion in Formatter().parse(english[key])
                if field is not None
            )
            actual_fields = Counter(
                field for _literal, field, _format, _conversion in Formatter().parse(translated)
                if field is not None
            )
        except ValueError as exc:
            errors.append(f"{path.name}: {key} contains invalid brace formatting: {exc}")
            continue
        if expected_fields != actual_fields:
            errors.append(
                f"{path.name}: {key} placeholder mismatch "
                f"(expected {dict(expected_fields)}, found {dict(actual_fields)})"
            )
    return errors

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--po-dir", type=Path, default=ROOT / "po")
    parser.add_argument("--write", action="store_true", help="write the POT and all 25 PO catalogs")
    parser.add_argument("--check", action="store_true", help="require complete, non-empty translations in all 25 catalogs")
    parser.add_argument("--report", action="store_true", help="report per-language coverage without failing")
    args = parser.parse_args()

    english = TRANSLATION_SOURCES["en"]
    keys = set(english)
    if args.write:
        args.po_dir.mkdir(parents=True, exist_ok=True)
        pot = render_catalog("en", english, {})
        pot = pot.replace("Language: en\n", "")
        (args.po_dir / "feclora.pot").write_text(pot, encoding="utf-8")
        for _label, language in LANGUAGES:
            path = args.po_dir / f"{language}.po"
            translated = translation_values(language, path, english)
            content = render_catalog(language, english, translated)
            path.write_text(content, encoding="utf-8")

    errors = []
    for _label, language in LANGUAGES:
        path = args.po_dir / f"{language}.po"
        problems = validate_catalog(path, english, require_complete=not args.report or args.check)
        if args.report and path.is_file():
            entries = parse_po(path)
            translated = sum(bool(entries.get(key, "").strip()) for key in keys)
            print(f"{language}: {translated}/{len(keys)} ({100 * translated / max(1, len(keys)):.1f}%)")
        errors.extend(problems)
    if args.check and errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    if errors and (args.check or args.report or not args.write):
        print("\n".join(errors), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
