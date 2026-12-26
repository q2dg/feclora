"""Validated, versioned metadata for Feclora disk, partition, LV and Stratis images.

The manifest describes artifacts, source geometry and optional storage-layer
provenance. It is not an instruction to write a target device and performs no
filesystem or block-device I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any


class ManifestValidationError(ValueError):
    """Raised when an image manifest is malformed or unsafe."""


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_IMAGE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,254}$")
_PARTITION_ID_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,64}$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_ARTIFACT_ROLES = {"disk-image", "disk-metadata", "partition-table", "boot-area", "partition-image", "logical-volume-image", "stratis-filesystem-image"}
_ARTIFACT_FORMATS = {"raw", "partclone", "qcow2"}
_COMPRESSIONS = {"none", "gzip", "zstd", "xz", "lz4"}


MAX_MANIFEST_BYTES = 1024 * 1024


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate manifest field: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number: {value}")


_STORAGE_SCOPES = {
    "whole_disk_bytes", "partition_bytes", "logical_volume_bytes", "stratis_filesystem_bytes",
    "encrypted_container_bytes", "decrypted_mapping_bytes",
}
_STORAGE_LAYERS = {
    "block_device", "luks2_container", "active_crypt_mapping",
    "lvm_logical_volume", "btrfs_filesystem", "stratis_filesystem",
}
_STORAGE_DEPENDENCIES = {
    "luks2_metadata", "lvm_pv_metadata", "lvm_vg_members",
    "lvm_volume_group", "btrfs_filesystem", "stratis_pool",
}


def _validate_storage_metadata(value: Any, image_type: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ManifestValidationError("storage metadata must be a JSON object")
    allowed = {
        "schema_version", "capture_scope", "source_layer", "luks_uuid",
        "lvm_vg_name", "lvm_vg_uuid", "lvm_lv_name", "lvm_lv_uuid", "btrfs_uuid",
        "stratis_pool_name", "stratis_pool_uuid", "stratis_filesystem_name", "stratis_filesystem_uuid",
        "btrfs_subvolume_id", "btrfs_subvolume_uuid", "btrfs_parent_uuid", "btrfs_device_count",
        "btrfs_received_uuid", "dependencies",
    }
    unknown = set(value) - allowed
    if unknown:
        raise ManifestValidationError(f"Unknown storage metadata fields: {', '.join(sorted(unknown))}")
    if value.get("schema_version") != 1 or isinstance(value.get("schema_version"), bool):
        raise ManifestValidationError("Unsupported storage metadata schema_version")
    scope = value.get("capture_scope")
    if not isinstance(scope, str) or scope not in _STORAGE_SCOPES:
        raise ManifestValidationError("Unsupported storage capture_scope")
    layer = value.get("source_layer")
    if not isinstance(layer, str) or layer not in _STORAGE_LAYERS:
        raise ManifestValidationError("Unsupported storage source_layer")
    if image_type == "disk" and scope != "whole_disk_bytes":
        raise ManifestValidationError("Disk image storage scope must be whole_disk_bytes")
    if image_type == "partition" and scope not in {"partition_bytes", "encrypted_container_bytes"}:
        raise ManifestValidationError("Partition image has an incompatible storage scope")
    if image_type == "stratis_filesystem" and scope != "stratis_filesystem_bytes":
        raise ManifestValidationError("Stratis filesystem image has an incompatible storage scope")
    if image_type == "logical_volume" and scope not in {
        "logical_volume_bytes", "encrypted_container_bytes", "decrypted_mapping_bytes"
    }:
        raise ManifestValidationError("Logical-volume image has an incompatible storage scope")
    if image_type == "stratis_filesystem":
        if layer != "stratis_filesystem":
            raise ManifestValidationError("Stratis filesystem image requires source_layer=stratis_filesystem")
        for key in ("stratis_pool_name", "stratis_pool_uuid", "stratis_filesystem_name", "stratis_filesystem_uuid"):
            if not isinstance(value.get(key), str) or not value[key]:
                raise ManifestValidationError(f"Stratis filesystem image requires storage.{key}")
        for key in ("stratis_pool_uuid", "stratis_filesystem_uuid"):
            if not _UUID_RE.fullmatch(value[key]):
                raise ManifestValidationError(f"storage.{key} must be a valid UUID")
    result = dict(value)
    for key in allowed - {"schema_version", "capture_scope", "source_layer", "dependencies", "btrfs_subvolume_id", "btrfs_device_count"}:
        item = value.get(key)
        if item is not None and (
            not isinstance(item, str) or not item or len(item) > 256
            or any(ord(ch) < 32 for ch in item)
        ):
            raise ManifestValidationError(f"storage.{key} must be a short non-empty string")
    if "btrfs_device_count" in value:
        device_count = value["btrfs_device_count"]
        if isinstance(device_count, bool) or not isinstance(device_count, int) or not 1 <= device_count <= 256:
            raise ManifestValidationError("storage.btrfs_device_count must be an integer between 1 and 256")
    if "btrfs_subvolume_id" in value:
        subvolume_id = value["btrfs_subvolume_id"]
        if isinstance(subvolume_id, bool) or not isinstance(subvolume_id, int) or subvolume_id < 0:
            raise ManifestValidationError("storage.btrfs_subvolume_id must be a non-negative integer")
    dependencies = value.get("dependencies", [])
    if not isinstance(dependencies, list):
        raise ManifestValidationError("storage.dependencies must be a list")
    normalized = []
    for dependency in dependencies:
        if not isinstance(dependency, dict) or set(dependency) != {"kind", "identity", "included_in_source_bytes"}:
            raise ManifestValidationError("Each storage dependency requires kind, identity and included_in_source_bytes")
        if not isinstance(dependency["kind"], str) or dependency["kind"] not in _STORAGE_DEPENDENCIES:
            raise ManifestValidationError("Unsupported storage dependency kind")
        identity = dependency["identity"]
        included = dependency["included_in_source_bytes"]
        if not isinstance(identity, str) or not identity or len(identity) > 256:
            raise ManifestValidationError("Storage dependency identity must be a short non-empty string")
        if not isinstance(included, bool):
            raise ManifestValidationError("Storage dependency included_in_source_bytes must be boolean")
        normalized.append(dict(dependency))
    if image_type == "stratis_filesystem":
        pool_uuid = value["stratis_pool_uuid"].lower()
        matching = [item for item in normalized if item["kind"] == "stratis_pool"]
        if (len(matching) != 1 or matching[0]["identity"].lower() != pool_uuid
                or matching[0]["included_in_source_bytes"] is not False):
            raise ManifestValidationError(
                "Stratis filesystem image requires exactly one matching external stratis_pool dependency"
            )
    result["dependencies"] = normalized
    return result


@dataclass(frozen=True)
class ImageArtifact:
    """One file belonging to an image set."""

    filename: str
    role: str
    format: str
    compression: str
    size_bytes: int
    sha256: str
    partition_id: str | None = None
    filesystem: str | None = None
    encryption: str = "none"
    compression_level: int | None = None
    source_offset_bytes: int | None = None
    source_length_bytes: int | None = None

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ImageArtifact":
        if not isinstance(value, dict):
            raise ManifestValidationError("Each artifact must be a JSON object")
        allowed = {
            "filename", "role", "format", "compression", "size_bytes",
            "sha256", "partition_id", "filesystem", "encryption", "compression_level",
            "source_offset_bytes", "source_length_bytes",
        }
        unknown = set(value) - allowed
        missing = allowed - set(value) - {"partition_id", "filesystem", "encryption", "compression_level", "source_offset_bytes", "source_length_bytes"}
        if unknown:
            raise ManifestValidationError(f"Unknown artifact fields: {', '.join(sorted(unknown))}")
        if missing:
            raise ManifestValidationError(f"Missing artifact fields: {', '.join(sorted(missing))}")

        filename = value.get("filename")
        if not isinstance(filename, str) or not _FILENAME_RE.fullmatch(filename):
            raise ManifestValidationError("Artifact filename must be a safe basename")
        if filename in {".", ".."} or "/" in filename or "\\" in filename:
            raise ManifestValidationError("Artifact filename must not contain path components")

        role = value.get("role")
        if not isinstance(role, str) or role not in _ARTIFACT_ROLES:
            raise ManifestValidationError("Unsupported artifact role")
        image_format = value.get("format")
        if not isinstance(image_format, str) or image_format not in _ARTIFACT_FORMATS:
            raise ManifestValidationError("Artifact format must be raw or partclone")
        compression = value.get("compression")
        if not isinstance(compression, str) or compression not in _COMPRESSIONS:
            raise ManifestValidationError("Unsupported artifact compression")

        size = value.get("size_bytes")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise ManifestValidationError("Artifact size_bytes must be a positive integer")
        digest = value.get("sha256")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise ManifestValidationError("Artifact sha256 must be 64 lowercase hexadecimal characters")

        partition_id = value.get("partition_id")
        filesystem = value.get("filesystem")
        encryption = value.get("encryption", "none")
        if not isinstance(encryption, str) or encryption not in {"none", "age"}:
            raise ManifestValidationError("Artifact encryption must be none or age")
        compression_level = value.get("compression_level")
        if compression == "none" and compression_level is not None:
            raise ManifestValidationError("Uncompressed artifacts must not specify compression_level")
        if compression_level is not None and (
            isinstance(compression_level, bool) or not isinstance(compression_level, int)
            or (compression == "gzip" and not 1 <= compression_level <= 9)
            or (compression == "xz" and not 0 <= compression_level <= 9)
            or (compression == "zstd" and not 1 <= compression_level <= 19)
            or (compression == "lz4" and not 1 <= compression_level <= 12)
            or compression not in {"gzip", "xz", "zstd", "lz4"}
        ):
            raise ManifestValidationError("gzip 1-9; xz 0-9; zstd 1-19; lz4 1-12")
        supported_filesystems = {"btrfs", "ext2", "ext3", "ext4", "exfat", "fat", "fat12", "fat16", "fat32", "vfat", "f2fs", "ntfs", "ntfs3", "xfs"}
        if filesystem is not None and (not isinstance(filesystem, str) or filesystem not in supported_filesystems):
            raise ManifestValidationError("Unsupported artifact filesystem")
        if role == "partition-image":
            if not isinstance(partition_id, str) or not _PARTITION_ID_RE.fullmatch(partition_id):
                raise ManifestValidationError("partition-image artifacts require a valid partition_id")
        elif partition_id is not None:
            raise ManifestValidationError("partition_id is only valid for partition-image artifacts")

        if image_format == "partclone" and role not in {"partition-image", "logical-volume-image", "stratis-filesystem-image"}:
            raise ManifestValidationError("Partclone format is only valid for partition or logical-volume image artifacts")
        if image_format == "qcow2" and (
            role not in {"disk-image", "partition-image"} or compression != "none"
        ):
            raise ManifestValidationError("QCOW2 is only valid for an uncompressed disk or partition image artifact")
        if role not in {"partition-image", "logical-volume-image", "stratis-filesystem-image"} and filesystem is not None:
            raise ManifestValidationError("filesystem is only valid for partition or logical-volume image artifacts")
        source_offset = value.get("source_offset_bytes")
        source_length = value.get("source_length_bytes")
        if (source_offset is None) != (source_length is None):
            raise ManifestValidationError("source range offset and length must be provided together")
        if source_offset is not None:
            if (isinstance(source_offset, bool) or not isinstance(source_offset, int) or source_offset < 0
                    or isinstance(source_length, bool) or not isinstance(source_length, int) or source_length <= 0):
                raise ManifestValidationError("source range offset/length are invalid")
            if role != "boot-area" or image_format != "raw":
                raise ManifestValidationError("source byte ranges are only valid for raw boot-area artifacts")
        if role == "boot-area" and source_offset is None:
            raise ManifestValidationError("boot-area artifacts require an explicit source byte range")
        return cls(filename, role, image_format, compression, size, digest, partition_id, filesystem, encryption, compression_level, source_offset, source_length)

    def to_dict(self) -> dict[str, Any]:
        result = {
            "filename": self.filename,
            "role": self.role,
            "format": self.format,
            "compression": self.compression,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
        }
        if self.partition_id is not None:
            result["partition_id"] = self.partition_id
        if self.filesystem is not None:
            result["filesystem"] = self.filesystem
        if self.encryption != "none":
            result["encryption"] = self.encryption
        if self.compression_level is not None:
            result["compression_level"] = self.compression_level
        if self.source_offset_bytes is not None:
            result["source_offset_bytes"] = self.source_offset_bytes
            result["source_length_bytes"] = self.source_length_bytes
        return result


@dataclass(frozen=True)
class PartitionLayoutEntry:
    """Normalized partition geometry and identity within a whole-disk image."""

    number: int
    start_lba: int
    size_lba: int
    type: str
    unique_id: str | None = None
    name: str | None = None
    flags: tuple[str, ...] = ()
    filesystem: str | None = None

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "PartitionLayoutEntry":
        if not isinstance(value, dict):
            raise ManifestValidationError("Each partition layout entry must be an object")
        allowed = {"number", "start_lba", "size_lba", "type", "unique_id", "name", "flags", "filesystem"}
        unknown = set(value) - allowed
        missing = {"number", "start_lba", "size_lba", "type"} - set(value)
        if unknown:
            raise ManifestValidationError(f"Unknown partition layout fields: {', '.join(sorted(unknown))}")
        if missing:
            raise ManifestValidationError(f"Missing partition layout fields: {', '.join(sorted(missing))}")
        number, start, size = value["number"], value["start_lba"], value["size_lba"]
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise ManifestValidationError("Partition number must be a positive integer")
        if isinstance(start, bool) or not isinstance(start, int) or start < 0:
            raise ManifestValidationError("Partition start_lba must be a non-negative integer")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise ManifestValidationError("Partition size_lba must be a positive integer")
        part_type = value["type"]
        if not isinstance(part_type, str) or not part_type or len(part_type) > 128 or any(ord(ch) < 32 for ch in part_type):
            raise ManifestValidationError("Partition type must be a short non-empty string")
        normalized = {}
        for key in ("unique_id", "name", "filesystem"):
            item = value.get(key)
            if item is not None and (not isinstance(item, str) or len(item) > 256 or any(ord(ch) < 32 for ch in item)):
                raise ManifestValidationError(f"Partition {key} must be a string of at most 256 printable characters")
            normalized[key] = item
        flags = value.get("flags", [])
        if not isinstance(flags, list) or any(
            not isinstance(flag, str) or not flag or len(flag) > 64 or any(ord(ch) < 32 for ch in flag)
            for flag in flags
        ) or len(set(flags)) != len(flags):
            raise ManifestValidationError("Partition flags must be a list of unique short strings")
        return cls(number, start, size, part_type, normalized["unique_id"], normalized["name"], tuple(flags), normalized["filesystem"])

    def to_dict(self) -> dict[str, Any]:
        result = {"number": self.number, "start_lba": self.start_lba, "size_lba": self.size_lba, "type": self.type}
        for key in ("unique_id", "name", "filesystem"):
            value = getattr(self, key)
            if value is not None:
                result[key] = value
        if self.flags:
            result["flags"] = list(self.flags)
        return result


@dataclass(frozen=True)
class ImageManifest:
    """Immutable manifest for a disk, partition or logical-volume image set."""

    image_id: str
    image_type: str
    source_size_bytes: int
    logical_sector_size: int
    partition_table: str
    artifacts: tuple[ImageArtifact, ...]
    schema_version: int = 1
    storage: dict[str, Any] | None = None
    partitions: tuple[PartitionLayoutEntry, ...] = ()

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ImageManifest":
        if not isinstance(value, dict):
            raise ManifestValidationError("Manifest must be a JSON object")
        allowed = {
            "schema_version", "image_id", "image_type", "source_size_bytes",
            "logical_sector_size", "partition_table", "artifacts", "storage", "partitions",
        }
        unknown = set(value) - allowed
        missing = allowed - set(value) - {"storage", "partitions"}
        if unknown:
            raise ManifestValidationError(f"Unknown manifest fields: {', '.join(sorted(unknown))}")
        if missing:
            raise ManifestValidationError(f"Missing manifest fields: {', '.join(sorted(missing))}")

        version = value.get("schema_version")
        if isinstance(version, bool) or version != 1:
            raise ManifestValidationError("Unsupported manifest schema_version")

        image_id = value.get("image_id")
        if not isinstance(image_id, str) or not _IMAGE_ID_RE.fullmatch(image_id):
            raise ManifestValidationError("image_id must be a simple identifier")

        image_type = value.get("image_type")
        if not isinstance(image_type, str) or image_type not in {"disk", "partition", "logical_volume", "stratis_filesystem"}:
            raise ManifestValidationError("image_type must be disk, partition, logical_volume or stratis_filesystem")

        source_size = value.get("source_size_bytes")
        if isinstance(source_size, bool) or not isinstance(source_size, int) or source_size <= 0:
            raise ManifestValidationError("source_size_bytes must be a positive integer")

        sector_size = value.get("logical_sector_size")
        if isinstance(sector_size, bool) or not isinstance(sector_size, int) or sector_size not in {512, 4096}:
            raise ManifestValidationError("logical_sector_size must be 512 or 4096")

        table = value.get("partition_table")
        if not isinstance(table, str) or table not in {"gpt", "mbr", "none", "unknown"}:
            raise ManifestValidationError("partition_table must be gpt, mbr, none, or unknown")
        if image_type in {"partition", "logical_volume", "stratis_filesystem"} and table != "none":
            raise ManifestValidationError("Partition images must use partition_table='none'")

        raw_artifacts = value.get("artifacts")
        if not isinstance(raw_artifacts, list) or not raw_artifacts:
            raise ManifestValidationError("artifacts must be a non-empty list")
        artifacts = tuple(ImageArtifact.from_dict(item) for item in raw_artifacts)
        if image_type in {"logical_volume", "stratis_filesystem"} and any(
            item.format == "qcow2" for item in artifacts
        ):
            raise ManifestValidationError("QCOW2 artifacts are only valid in disk or partition images")
        filenames = [item.filename for item in artifacts]
        if len(set(filenames)) != len(filenames):
            raise ManifestValidationError("Artifact filenames must be unique")

        roles = [item.role for item in artifacts]
        if image_type == "disk" and "partition-table" not in roles:
            raise ManifestValidationError("Disk image requires a partition-table artifact")
        if image_type == "disk" and not ({"disk-image", "partition-image"} & set(roles)) and not (value.get("partitions") and "boot-area" in roles):
            raise ManifestValidationError("Disk image requires at least one data artifact")
        if image_type == "partition" and "partition-image" not in roles:
            raise ManifestValidationError("Partition image requires a partition-image artifact")
        if image_type == "stratis_filesystem" and roles != ["stratis-filesystem-image"]:
            raise ManifestValidationError("Stratis filesystem image requires exactly one stratis-filesystem-image artifact")
        if image_type == "stratis_filesystem" and (
            artifacts[0].format != "partclone" or artifacts[0].filesystem != "xfs"
        ):
            raise ManifestValidationError("Stratis filesystem images require a Partclone XFS artifact")
        if image_type == "logical_volume" and roles != ["logical-volume-image"]:
            raise ManifestValidationError("Logical-volume image requires exactly one logical-volume-image artifact and no other artifact roles")
        if image_type != "logical_volume" and "logical-volume-image" in roles:
            raise ManifestValidationError("logical-volume-image artifacts require image_type='logical_volume'")
        if image_type == "logical_volume" and "partition-image" in roles:
            raise ManifestValidationError("Logical-volume manifests cannot contain partition-image artifacts")
        if "disk-image" in roles and any(
            item.role == "disk-image" and item.format not in {"raw", "qcow2"} for item in artifacts
        ):
            raise ManifestValidationError("Whole-disk artifacts must use raw or qcow2 format")
        if image_type in {"partition", "logical_volume"} and any(
            role in {"partition-table", "disk-metadata", "boot-area"} for role in roles
        ):
            raise ManifestValidationError("Partition/logical-volume images cannot contain whole-disk metadata artifacts")

        raw_partitions = value.get("partitions", [])
        if not isinstance(raw_partitions, list):
            raise ManifestValidationError("partitions must be a list")
        if image_type != "disk" and raw_partitions:
            raise ManifestValidationError("Partition layout is only valid for whole-disk images")
        partitions = tuple(PartitionLayoutEntry.from_dict(item) for item in raw_partitions)
        if image_type == "disk":
            bundle_artifacts = [item for item in artifacts if item.role == "partition-image"]
            range_artifacts = [item for item in artifacts if item.role == "boot-area"]
            if partitions and (bundle_artifacts or range_artifacts):
                if any(item.role == "disk-image" for item in artifacts):
                    raise ManifestValidationError("Disk images cannot mix a monolithic disk-image artifact with bundle payloads")
                if not partitions:
                    raise ManifestValidationError("Partition bundle requires a normalized partition layout")
                expected_ids = {f"p{item.number}" for item in partitions}
                actual_ids = [item.partition_id for item in bundle_artifacts]
                if set(actual_ids) != expected_ids or len(actual_ids) != len(expected_ids):
                    raise ManifestValidationError("Partition bundle must contain exactly one payload for every partition")
                partition_by_id = {f"p{item.number}": item for item in partitions}
                coverage = []
                for artifact in bundle_artifacts:
                    part = partition_by_id[artifact.partition_id]
                    offset = part.start_lba * sector_size
                    length = part.size_lba * sector_size
                    coverage.append((offset, offset + length, artifact.filename))
                for artifact in range_artifacts:
                    end = artifact.source_offset_bytes + artifact.source_length_bytes
                    if end > source_size:
                        raise ManifestValidationError("Raw source range exceeds disk geometry")
                    coverage.append((artifact.source_offset_bytes, end, artifact.filename))
                coverage.sort()
                cursor = 0
                for start, end, filename in coverage:
                    if start != cursor:
                        reason = "overlap" if start < cursor else "uncovered source bytes"
                        raise ManifestValidationError(f"Partition bundle has {reason} before artifact {filename}")
                    cursor = end
                if cursor != source_size:
                    raise ManifestValidationError("Partition bundle does not account for every source byte")
        if partitions:
            numbers = [item.number for item in partitions]
            if len(numbers) != len(set(numbers)):
                raise ManifestValidationError("Partition numbers must be unique")
            ordered = sorted(partitions, key=lambda item: (item.start_lba, item.number))
            if list(partitions) != ordered:
                raise ManifestValidationError("Partition layout entries must be ordered by start_lba")
            previous_end = 0
            max_lba = source_size // sector_size
            for item in partitions:
                if item.start_lba < previous_end:
                    raise ManifestValidationError("Partition layout ranges must not overlap")
                if item.start_lba + item.size_lba > max_lba:
                    raise ManifestValidationError("Partition layout range exceeds source disk geometry")
                previous_end = item.start_lba + item.size_lba

        storage = value.get("storage")
        if image_type in {"logical_volume", "stratis_filesystem"} and storage is None:
            raise ManifestValidationError("Logical-volume and Stratis filesystem manifests require storage metadata")
        if storage is not None:
            storage = _validate_storage_metadata(storage, image_type)

        return cls(
            image_id=image_id,
            image_type=image_type,
            source_size_bytes=source_size,
            logical_sector_size=sector_size,
            partition_table=table,
            artifacts=artifacts,
            storage=storage,
            partitions=partitions,
            schema_version=1,
        )

    @classmethod
    def from_json(cls, document: str) -> "ImageManifest":
        if not isinstance(document, str):
            raise ManifestValidationError("Manifest must be UTF-8 JSON text")
        try:
            if len(document.encode("utf-8")) > MAX_MANIFEST_BYTES:
                raise ManifestValidationError("Manifest exceeds the 1 MiB size limit")
            value = json.loads(
                document, object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
        except ManifestValidationError:
            raise
        except (TypeError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise ManifestValidationError("Manifest is not valid, unambiguous JSON") from exc
        return cls.from_dict(value)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "image_id": self.image_id,
            "image_type": self.image_type,
            "source_size_bytes": self.source_size_bytes,
            "logical_sector_size": self.logical_sector_size,
            "partition_table": self.partition_table,
            "artifacts": [artifact.to_dict() for artifact in self.artifacts],
            **({"storage": self.storage} if self.storage is not None else {}),
            **({"partitions": [partition.to_dict() for partition in self.partitions]} if self.partitions else {}),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=2) + "\n"
