"""Deterministic strategy planner for whole-disk Partclone bundles.

This module performs no device I/O. It divides the source disk into a complete,
non-overlapping sequence of partition and raw-range segments. Filesystems are
eligible for Partclone only when the caller confirms the matching executable
is available; every uncertain or opaque partition falls back to RAW.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping


class DiskBundlePlanError(ValueError):
    """The source geometry cannot be represented as a safe bundle plan."""


@dataclass(frozen=True)
class BundleSegment:
    """One byte range in the exact source-disk address space."""

    kind: str
    start_bytes: int
    length_bytes: int
    format: str
    partition_number: int | None = None
    filesystem: str | None = None
    reason: str = ""

    @property
    def end_bytes(self) -> int:
        return self.start_bytes + self.length_bytes


# The names here are filesystem identifiers, not executable paths. The caller
# supplies the set it actually found in PATH, keeping discovery out of policy.
_PARTCLONE_FILESYSTEMS = {
    "btrfs", "ext2", "ext3", "ext4", "exfat", "f2fs", "fat", "fat12",
    "fat16", "fat32", "ntfs", "ntfs3", "vfat", "xfs",
}


def plan_whole_disk_bundle(
    source_size_bytes: int,
    logical_sector_size: int,
    partitions: Iterable[object],
    filesystems: Mapping[int, str | None],
    available_partclone: Iterable[str],
) -> tuple[BundleSegment, ...]:
    """Plan a complete bundle, preserving all non-filesystem bytes as RAW.

    partitions accepts PartitionLayoutEntry-like objects exposing number,
    start_lba and size_lba. filesystems maps partition numbers to lsblk
    filesystem identifiers. available_partclone contains normalized filesystem
    identifiers for which a usable Partclone executable has already been found.
    """
    if (isinstance(source_size_bytes, bool) or not isinstance(source_size_bytes, int)
            or source_size_bytes <= 0):
        raise DiskBundlePlanError("source_size_bytes must be a positive integer")
    if (isinstance(logical_sector_size, bool) or not isinstance(logical_sector_size, int)
            or logical_sector_size not in {512, 4096}):
        raise DiskBundlePlanError("logical_sector_size must be 512 or 4096")
    if source_size_bytes % logical_sector_size:
        raise DiskBundlePlanError("source size must be aligned to the logical sector size")

    try:
        entries = list(partitions)
        available = {str(item).lower() for item in available_partclone}
    except (TypeError, ValueError) as exc:
        raise DiskBundlePlanError("partitions and available_partclone must be iterable") from exc

    total_lba = source_size_bytes // logical_sector_size
    normalized: list[tuple[int, int, int]] = []
    seen_numbers: set[int] = set()
    for entry in entries:
        try:
            number = entry.number
            start_lba = entry.start_lba
            size_lba = entry.size_lba
        except AttributeError as exc:
            raise DiskBundlePlanError("each partition must expose number, start_lba and size_lba") from exc
        if (isinstance(number, bool) or not isinstance(number, int) or number < 1
                or number in seen_numbers):
            raise DiskBundlePlanError("partition numbers must be unique positive integers")
        if (isinstance(start_lba, bool) or not isinstance(start_lba, int) or start_lba < 0
                or isinstance(size_lba, bool) or not isinstance(size_lba, int) or size_lba <= 0):
            raise DiskBundlePlanError("partition LBA geometry is invalid")
        end_lba = start_lba + size_lba
        if end_lba > total_lba:
            raise DiskBundlePlanError(f"partition {number} exceeds source disk geometry")
        seen_numbers.add(number)
        normalized.append((number, start_lba, end_lba))

    normalized.sort(key=lambda item: (item[1], item[0]))
    segments: list[BundleSegment] = []
    cursor_lba = 0

    def add_raw(start_lba: int, end_lba: int, reason: str) -> None:
        if end_lba > start_lba:
            segments.append(BundleSegment(
                kind="raw-range",
                start_bytes=start_lba * logical_sector_size,
                length_bytes=(end_lba - start_lba) * logical_sector_size,
                format="raw",
                reason=reason,
            ))

    for number, start_lba, end_lba in normalized:
        if start_lba < cursor_lba:
            raise DiskBundlePlanError("partition ranges overlap")
        add_raw(cursor_lba, start_lba, "unallocated or non-partition disk region")

        filesystem = filesystems.get(number)
        if filesystem is not None:
            filesystem = filesystem.strip().lower() or None
        if filesystem in _PARTCLONE_FILESYSTEMS and filesystem in available:
            segments.append(BundleSegment(
                kind="partition",
                start_bytes=start_lba * logical_sector_size,
                length_bytes=(end_lba - start_lba) * logical_sector_size,
                format="partclone",
                partition_number=number,
                filesystem=filesystem,
                reason="recognized filesystem and matching Partclone executable available",
            ))
        else:
            if filesystem in _PARTCLONE_FILESYSTEMS:
                reason = "matching Partclone executable unavailable; preserving partition as RAW"
            elif filesystem:
                reason = f"filesystem {filesystem!r} is opaque or unsupported; preserving partition as RAW"
            else:
                reason = "filesystem could not be identified; preserving partition as RAW"
            segments.append(BundleSegment(
                kind="partition",
                start_bytes=start_lba * logical_sector_size,
                length_bytes=(end_lba - start_lba) * logical_sector_size,
                format="raw",
                partition_number=number,
                filesystem=filesystem,
                reason=reason,
            ))
        cursor_lba = end_lba

    add_raw(cursor_lba, total_lba, "trailing non-partition disk region")
    if not segments:
        add_raw(0, total_lba, "disk has no partition entries; preserving entire disk as RAW")

    # Assert the planner's central invariant before exposing its output.
    expected_start = 0
    for segment in segments:
        if segment.start_bytes != expected_start or segment.length_bytes <= 0:
            raise DiskBundlePlanError("internal error: planned segments do not form exact disk coverage")
        expected_start = segment.end_bytes
    if expected_start != source_size_bytes:
        raise DiskBundlePlanError("internal error: planned segments do not cover the complete disk")
    return tuple(segments)
