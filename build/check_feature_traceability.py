#!/usr/bin/env python3
"""Validate source/test references in the feature traceability index."""
from __future__ import annotations

import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "docs/FEATURE-TRACEABILITY.md"
MATRIX = ROOT / "docs/FEATURE-MATRIX.md"


def feature_table_errors(lines: list[str]) -> list[str]:
    """Reject blank lines that split feature rows into separate Markdown tables."""
    errors: list[str] = []
    previous_row: int | None = None
    for line_number, line in enumerate(lines, 1):
        if not re.match(r"^\\| F[0-9]{2} \\|", line):
            continue
        if previous_row is not None and line_number != previous_row + 1:
            errors.append(
                f"{INDEX.name}:{line_number}: feature rows must be contiguous in one Markdown table"
            )
        previous_row = line_number
    return errors


def main() -> int:
    if not INDEX.is_file() or not MATRIX.is_file():
        print("Feature matrix or traceability index is missing.", file=sys.stderr)
        return 1
    identifiers: set[str] = set()
    rows = 0
    index_lines = INDEX.read_text(encoding="utf-8").splitlines()
    errors: list[str] = feature_table_errors(index_lines)
    for line_number, line in enumerate(index_lines, 1):
        if not re.match(r"^\| F[0-9]{2} \|", line):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) != 5:
            errors.append(f"{INDEX.name}:{line_number}: expected five table columns")
            continue
        identifier = cells[0]
        if identifier in identifiers:
            errors.append(f"{INDEX.name}:{line_number}: duplicate feature ID {identifier}")
        identifiers.add(identifier)
        paths = re.findall(r"`([^`]+)`", line)
        source_paths = [value for value in paths if value.startswith(("src/", "build/", "kickstart/", "docs/"))]
        test_paths = [value for value in paths if value.startswith("tests/")]
        if not source_paths or not test_paths:
            errors.append(f"{INDEX.name}:{line_number}: feature needs source and automated-test references")
        for value in source_paths + test_paths:
            candidate = (ROOT / value).resolve()
            if ROOT not in candidate.parents or not candidate.is_file():
                errors.append(f"{INDEX.name}:{line_number}: referenced path does not exist: {value}")
                continue
            content = candidate.read_text(encoding="utf-8")
            if not content.strip():
                errors.append(f"{INDEX.name}:{line_number}: referenced file is empty: {value}")
            if value.startswith("tests/") and not re.search(r"\bdef\s+test_|\bclass\s+\w*(?:Test|Tests)\b", content):
                errors.append(f"{INDEX.name}:{line_number}: referenced test file has no discoverable test cases: {value}")
        rows += 1
    if rows < 15:
        errors.append("Traceability index must contain at least fifteen feature rows.")
    matrix = MATRIX.read_text(encoding="utf-8")
    for term in ("Implemented", "Automated", "Operator validation"):
        if term not in matrix:
            errors.append(f"Feature matrix is missing status term: {term}")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"Feature traceability verified: {rows} features, {len(identifiers)} unique IDs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
