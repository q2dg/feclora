"""Validate lsblk's partition inventory against the canonical disk layout."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Sequence


class PartitionInventoryError(ValueError):
    """The live block-device tree does not match the recorded partition layout."""


@dataclass(frozen=True)
class PartitionSource:
    number: int
    path: str
    size_bytes: int
    filesystem: str | None


def parse_lsblk_partition_inventory(
    document: str,
    layout: Sequence[Any],
    logical_sector_size: int,
) -> tuple[PartitionSource, ...]:
    """Resolve each manifest partition to exactly one live /dev block path."""
    if logical_sector_size not in {512, 4096}:
        raise PartitionInventoryError("unsupported logical sector size")
    try:
        root = json.loads(document)
    except (TypeError, json.JSONDecodeError) as exc:
        raise PartitionInventoryError("lsblk returned invalid JSON") from exc
    if not isinstance(root, dict) or not isinstance(root.get("blockdevices"), list):
        raise PartitionInventoryError("lsblk JSON has no blockdevices list")
    devices = root["blockdevices"]
    if len(devices) != 1 or not isinstance(devices[0], dict) or devices[0].get("type") != "disk":
        raise PartitionInventoryError("lsblk must describe exactly one whole-disk source")

    expected = {item.number: item for item in layout}
    if len(expected) != len(layout):
        raise PartitionInventoryError("canonical partition layout contains duplicate numbers")
    found: dict[int, PartitionSource] = {}

    def walk(items: Any) -> None:
        if not isinstance(items, list):
            raise PartitionInventoryError("lsblk children must be a list")
        for item in items:
            if not isinstance(item, dict):
                raise PartitionInventoryError("lsblk device entry must be an object")
            if item.get("type") == "part":
                number = item.get("partn")
                if isinstance(number, str) and number.isdecimal():
                    number = int(number)
                if isinstance(number, bool) or not isinstance(number, int) or number < 1:
                    raise PartitionInventoryError("lsblk partition has no valid PARTN")
                path = item.get("path")
                size = item.get("size")
                start = item.get("start")
                if not isinstance(path, str) or not path.startswith("/dev/") or "\x00" in path:
                    raise PartitionInventoryError(f"partition {number} has an invalid device path")
                if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
                    raise PartitionInventoryError(f"partition {number} has an invalid byte size")
                if isinstance(start, str) and start.isdecimal():
                    start = int(start)
                if isinstance(start, bool) or not isinstance(start, int) or start < 0:
                    raise PartitionInventoryError(f"partition {number} has an invalid start sector")
                expected_entry = expected.get(number)
                if expected_entry is None:
                    raise PartitionInventoryError(f"lsblk reports unexpected partition {number}")
                if start != expected_entry.start_lba or size != expected_entry.size_lba * logical_sector_size:
                    raise PartitionInventoryError(f"partition {number} geometry differs from sfdisk layout")
                filesystem = item.get("fstype")
                if filesystem in (None, "", "-"):
                    filesystem = None
                elif not isinstance(filesystem, str) or len(filesystem) > 64:
                    raise PartitionInventoryError(f"partition {number} has invalid filesystem metadata")
                if number in found:
                    raise PartitionInventoryError(f"partition number {number} appears more than once")
                found[number] = PartitionSource(number, path, size, filesystem.lower() if filesystem else None)
            children = item.get("children")
            if children is not None:
                walk(children)

    walk(devices)
    if set(found) != set(expected):
        missing = sorted(set(expected) - set(found))
        raise PartitionInventoryError("lsblk partition inventory is incomplete: " + ", ".join(map(str, missing)))
    return tuple(found[number] for number in sorted(found))
