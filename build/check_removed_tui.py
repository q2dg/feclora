#!/usr/bin/env python3
"""Reject stale Textual/TUI frontend code, dependencies and service references."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TEXTUAL = "text" + "ual"
TUI = "t" + "ui"
FORBIDDEN = (
    re.compile(r"\\b" + re.escape(TEXTUAL) + r"\\b", re.IGNORECASE),
    re.compile(r"\bfrom\s+" + re.escape(TEXTUAL) + r"\b", re.IGNORECASE),
    re.compile(r"\bimport\s+" + re.escape(TEXTUAL) + r"\b", re.IGNORECASE),
    re.compile(re.escape(TEXTUAL + "-dev"), re.IGNORECASE),
    re.compile(re.escape("feclora-" + TUI), re.IGNORECASE),
    re.compile(re.escape(TUI + "_api"), re.IGNORECASE),
    re.compile(re.escape("validate-" + TEXTUAL + "-boot"), re.IGNORECASE),
)


def main() -> int:
    result = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True
    )
    paths = [Path(item.decode("utf-8")) for item in result.stdout.split(b"\0") if item]
    errors: list[str] = []
    for path in paths:
        if TUI in path.name.lower() and path.name != Path(__file__).name:
            errors.append(f"obsolete TUI-named path: {path}")
            continue
        if path == Path(__file__).relative_to(ROOT):
            continue
        full_path = ROOT / path
        try:
            content = full_path.read_text(encoding="utf-8")
        except (UnicodeError, OSError):
            continue
        for pattern in FORBIDDEN:
            if pattern.search(content):
                errors.append(f"obsolete frontend reference ({pattern.pattern}): {path}")
                break
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"Removed frontend audit passed ({len(paths)} tracked files scanned).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
