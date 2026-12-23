#!/usr/bin/env python3
"""Compile validated Feclora gettext catalogs into GNU MO files."""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from feclora.ui_catalog import UI_LANGUAGES  # noqa: E402
from feclora import ui_catalog  # noqa: E402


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
            from importlib.util import spec_from_file_location, module_from_spec
            spec = spec_from_file_location("feclora_gettext_exporter", ROOT / "build/export_gettext_catalogs.py")
            if spec is None or spec.loader is None:
                raise RuntimeError("Cannot load gettext catalog validator")
            exporter = module_from_spec(spec)
            spec.loader.exec_module(exporter)
            errors = exporter.validate_catalog(source, ui_catalog.TRANSLATION_SOURCES["en"])
            if errors:
                print("\\n".join(errors), file=sys.stderr)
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
