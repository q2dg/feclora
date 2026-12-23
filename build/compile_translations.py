#!/usr/bin/env python3
"""Compile validated Feclora gettext catalogs into GNU MO files."""
from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from feclora.ui_catalog import UI_LANGUAGES, TRANSLATION_SOURCES  # noqa: E402

EXPORTER_SPEC = importlib.util.spec_from_file_location(
    "feclora_gettext_exporter", ROOT / "build/export_gettext_catalogs.py"
)
if EXPORTER_SPEC is None or EXPORTER_SPEC.loader is None:
    raise RuntimeError("Cannot load gettext catalog validator")
EXPORTER = importlib.util.module_from_spec(EXPORTER_SPEC)
EXPORTER_SPEC.loader.exec_module(EXPORTER)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--po-dir", type=Path, default=ROOT / "po")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "src/feclora/locale")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="feclora-gettext-") as temporary:
        temporary_root = Path(temporary)
        for _label, language in UI_LANGUAGES:
            source = args.po_dir / f"{language}.po"
            if not source.is_file():
                print(f"Missing gettext catalog: {source}", file=sys.stderr)
                return 1
            errors = EXPORTER.validate_catalog(source, TRANSLATION_SOURCES["en"])
            if errors:
                print("\n".join(errors), file=sys.stderr)
                return 1
            destination = (
                temporary_root / f"{language}.mo"
                if args.check_only
                else args.output_dir / language / "LC_MESSAGES" / "feclora.mo"
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            result = subprocess.run(
                ["msgfmt", "--check", "--check-format", "-o", str(destination), str(source)],
                check=False,
            )
            if result.returncode:
                return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
