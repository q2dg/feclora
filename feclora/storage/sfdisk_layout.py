"""Parse sfdisk dump output into the canonical partition-layout model."""

from __future__ import annotations

import re

from .image_manifest import ManifestValidationError, PartitionLayoutEntry


_ROW_RE = re.compile(r"^\s*(\S+)\s*:\s*(.*?)\s*$")
_FIELD_RE = re.compile(r'([A-Za-z][A-Za-z0-9_-]*)\s*=\s*(?:"((?:\\.|[^"])*)"|([^,\s]+))')
_NUMBER_RE = re.compile(r"(?:p)?([0-9]+)$")


def parse_sfdisk_dump(document: str) -> tuple[PartitionLayoutEntry, ...]:
    """Parse sfdisk --dump output; reject ambiguous or unsupported geometry."""
    if not isinstance(document, str):
        raise ManifestValidationError("sfdisk partition table must be text")
    unit = None
    entries = []
    for line in document.splitlines():
        stripped = line.strip()
        if stripped.startswith("unit:"):
            unit = stripped.partition(":")[2].strip()
            continue
        row = _ROW_RE.match(line)
        if row is None:
            continue
        device, payload = row.groups()
        if not device.startswith("/dev/"):
            continue
        if not payload or payload.startswith("#"):
            continue
        number_match = _NUMBER_RE.search(device)
        if number_match is None:
            raise ManifestValidationError(f"Cannot determine partition number from sfdisk device {device!r}")
        fields = {}
        for match in _FIELD_RE.finditer(payload):
            fields[match.group(1)] = match.group(2) if match.group(2) is not None else match.group(3)
        if not {"start", "size", "type"}.issubset(fields):
            raise ManifestValidationError(f"sfdisk partition row for {device!r} lacks start, size or type")
        if unit not in {None, "sectors"}:
            raise ManifestValidationError(f"Unsupported sfdisk partition-table unit: {unit}")
        try:
            start_lba, size_lba = int(fields["start"], 10), int(fields["size"], 10)
        except ValueError as exc:
            raise ManifestValidationError(f"sfdisk partition row for {device!r} has invalid geometry") from exc
        flags = []
        if re.search(r"(?:^|,)\s*bootable\s*(?:,|$)", payload):
            flags.append("bootable")
        if fields.get("attrs"):
            flags.extend(flag.strip() for flag in fields["attrs"].split(",") if flag.strip())
        entry = {
            "number": int(number_match.group(1)),
            "start_lba": start_lba,
            "size_lba": size_lba,
            "type": fields["type"],
            "flags": flags,
        }
        if fields.get("uuid"):
            entry["unique_id"] = fields["uuid"]
        if fields.get("name"):
            entry["name"] = fields["name"]
        entries.append(PartitionLayoutEntry.from_dict(entry))
    entries.sort(key=lambda item: (item.start_lba, item.number))
    return tuple(entries)
