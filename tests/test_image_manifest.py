import unittest

from feclora.storage.image_manifest import ImageManifest, ManifestValidationError


def artifact(**changes):
    value = {
        "filename": "partition-1.img.zst",
        "role": "partition-image",
        "format": "partclone",
        "compression": "zstd",
        "size_bytes": 4096,
        "sha256": "a" * 64,
        "partition_id": "1",
    }
    value.update(changes)
    if value["role"] in {"partition-image", "logical-volume-image"} and value["format"] == "partclone":
        value.setdefault("filesystem", "ext4")
    if value["role"] not in {"partition-image", "logical-volume-image"}:
        value.pop("filesystem", None)
    return value


def disk_manifest(**changes):
    value = {
        "schema_version": 1,
        "image_id": "golden-image",
        "image_type": "disk",
        "source_size_bytes": 1000000,
        "logical_sector_size": 512,
        "partition_table": "gpt",
        "artifacts": [
            artifact(filename="partition-1.img.zst"),
            artifact(
                filename="partition-table.sfdisk",
                role="partition-table",
                format="raw",
                compression="none",
                partition_id=None,
            ),
        ],
    }
    value.update(changes)
    return value


class ImageManifestTests(unittest.TestCase):
    def test_partition_layout_is_normalized_validated_and_round_trips(self):
        value = disk_manifest(source_size_bytes=10000000, artifacts=[
            artifact(filename="disk.raw", role="disk-image", format="raw", compression="none", partition_id=None),
            artifact(filename="table.sfdisk", role="partition-table", format="raw", compression="none", partition_id=None),
        ], partitions=[
            {"number": 1, "start_lba": 2048, "size_lba": 4096, "type": "8300",
             "unique_id": "part-1", "name": "root", "flags": ["boot"], "filesystem": "ext4"},
            {"number": 2, "start_lba": 8192, "size_lba": 2048, "type": "8200"},
        ])
        manifest = ImageManifest.from_dict(value)
        self.assertEqual(manifest.partitions[0].number, 1)
        self.assertEqual(manifest.partitions[0].flags, ("boot",))
        self.assertEqual(ImageManifest.from_json(manifest.to_json()), manifest)

    def test_partition_layout_rejects_overlap_out_of_bounds_and_unordered_entries(self):
        base = {"number": 1, "start_lba": 2048, "size_lba": 4096, "type": "8300"}
        overlapping = [base, {"number": 2, "start_lba": 4096, "size_lba": 2048, "type": "8200"}]
        with self.assertRaisesRegex(ManifestValidationError, "overlap"):
            ImageManifest.from_dict(disk_manifest(source_size_bytes=10000000, artifacts=[
            artifact(filename="disk.raw", role="disk-image", format="raw", compression="none", partition_id=None),
            artifact(filename="table.sfdisk", role="partition-table", format="raw", compression="none", partition_id=None),
        ], partitions=overlapping))
        outside = [{**base, "start_lba": 1900, "size_lba": 100000}]
        with self.assertRaisesRegex(ManifestValidationError, "exceeds"):
            ImageManifest.from_dict(disk_manifest(source_size_bytes=10000000, artifacts=[
            artifact(filename="disk.raw", role="disk-image", format="raw", compression="none", partition_id=None),
            artifact(filename="table.sfdisk", role="partition-table", format="raw", compression="none", partition_id=None),
        ], partitions=outside))
        unordered = [dict(base, number=2, start_lba=8192), dict(base, number=1, start_lba=2048)]
        with self.assertRaisesRegex(ManifestValidationError, "ordered"):
            ImageManifest.from_dict(disk_manifest(source_size_bytes=10000000, artifacts=[
            artifact(filename="disk.raw", role="disk-image", format="raw", compression="none", partition_id=None),
            artifact(filename="table.sfdisk", role="partition-table", format="raw", compression="none", partition_id=None),
        ], partitions=unordered))

    def test_partition_layout_rejects_duplicate_numbers_and_non_disk_scope(self):
        duplicate = [
            {"number": 1, "start_lba": 2048, "size_lba": 1024, "type": "8300"},
            {"number": 1, "start_lba": 4096, "size_lba": 1024, "type": "8300"},
        ]
        with self.assertRaisesRegex(ManifestValidationError, "unique"):
            ImageManifest.from_dict(disk_manifest(artifacts=[
            artifact(filename="disk.raw", role="disk-image", format="raw", compression="none", partition_id=None),
            artifact(filename="table.sfdisk", role="partition-table", format="raw", compression="none", partition_id=None),
        ], partitions=duplicate))
        with self.assertRaisesRegex(ManifestValidationError, "only valid"):
            ImageManifest.from_dict({
                "schema_version": 1, "image_id": "part-layout", "image_type": "partition",
                "source_size_bytes": 1000000, "logical_sector_size": 512, "partition_table": "none",
                "artifacts": [artifact()],
                "partitions": [{"number": 1, "start_lba": 0, "size_lba": 10, "type": "8300"}],
            })

    def _complete_bundle(self):
        return {
            "schema_version": 1, "image_id": "bundle", "image_type": "disk",
            "source_size_bytes": 5120, "logical_sector_size": 512, "partition_table": "gpt",
            "partitions": [{"number": 1, "start_lba": 2, "size_lba": 4, "type": "8300", "filesystem": "ext4"}],
            "artifacts": [
                artifact(filename="p1.partclone.zst", partition_id="p1"),
                artifact(filename="head.raw", role="boot-area", format="raw", compression="none",
                         partition_id=None, size_bytes=1024, source_offset_bytes=0, source_length_bytes=1024),
                artifact(filename="tail.raw", role="boot-area", format="raw", compression="none",
                         partition_id=None, size_bytes=2048, source_offset_bytes=3072, source_length_bytes=2048),
                artifact(filename="table.sfdisk", role="partition-table", format="raw", compression="none",
                         partition_id=None),
            ],
        }

    def test_complete_partition_bundle_accounts_for_every_source_byte(self):
        manifest = ImageManifest.from_dict(self._complete_bundle())
        decoded = ImageManifest.from_json(manifest.to_json())
        ranges = [item for item in decoded.artifacts if item.role == "boot-area"]
        self.assertEqual([(item.source_offset_bytes, item.source_length_bytes) for item in ranges],
                         [(0, 1024), (3072, 2048)])

    def test_partition_bundle_rejects_uncovered_or_overlapping_raw_ranges(self):
        value = self._complete_bundle()
        value["artifacts"][2]["source_offset_bytes"] = 3000
        with self.assertRaisesRegex(ManifestValidationError, "overlap"):
            ImageManifest.from_dict(value)
        value = self._complete_bundle()
        value["artifacts"][2]["source_offset_bytes"] = 3584
        value["artifacts"][2]["source_length_bytes"] = 1536
        value["artifacts"][2]["size_bytes"] = 1536
        with self.assertRaisesRegex(ManifestValidationError, "uncovered"):
            ImageManifest.from_dict(value)

    def test_partition_bundle_requires_exactly_one_payload_per_partition(self):
        value = self._complete_bundle()
        value["artifacts"] = [item for item in value["artifacts"] if item.get("partition_id") != "p1"]
        with self.assertRaisesRegex(ManifestValidationError, "exactly one payload"):
            ImageManifest.from_dict(value)

    def test_raw_source_ranges_are_only_valid_for_boot_area_artifacts(self):
        with self.assertRaisesRegex(ManifestValidationError, "only valid"):
            ImageManifest.from_dict({
                "schema_version": 1, "image_id": "part-range", "image_type": "partition",
                "source_size_bytes": 5120, "logical_sector_size": 512, "partition_table": "none",
                "artifacts": [artifact(source_offset_bytes=0, source_length_bytes=5120)],
            })

    def test_manifest_rejects_duplicate_fields_and_non_finite_numbers(self):
        duplicate = disk_manifest()
        import json
        encoded = json.dumps(duplicate, separators=(",", ":"))
        encoded = encoded.replace('"schema_version":1', '"schema_version":1,"schema_version":1', 1)
        with self.assertRaisesRegex(ManifestValidationError, "unambiguous JSON"):
            ImageManifest.from_json(encoded)
        non_finite = encoded.replace('"schema_version":1,"schema_version":1', '"schema_version":NaN')
        with self.assertRaisesRegex(ManifestValidationError, "unambiguous JSON"):
            ImageManifest.from_json(non_finite)

    def test_manifest_rejects_documents_over_one_mib(self):
        with self.assertRaisesRegex(ManifestValidationError, "1 MiB"):
            ImageManifest.from_json(" " * (1024 * 1024 + 1))

    def test_validates_and_round_trips_disk_manifest(self):
        manifest = ImageManifest.from_dict(disk_manifest())
        decoded = ImageManifest.from_json(manifest.to_json())
        self.assertEqual(decoded, manifest)
        self.assertEqual(decoded.image_type, "disk")

    def test_rejects_path_traversal_artifact_names(self):
        for filename in ("../disk.img", "/tmp/disk.img", "subdir/file.img", ".."):
            with self.subTest(filename=filename):
                with self.assertRaises(ManifestValidationError):
                    ImageManifest.from_dict(disk_manifest(artifacts=[
                        artifact(filename=filename),
                        artifact(
                            filename="partition-table.sfdisk",
                            role="partition-table",
                            format="raw",
                            compression="none",
                            partition_id=None,
                        ),
                    ]))

    def test_rejects_duplicate_artifact_names(self):
        with self.assertRaisesRegex(ManifestValidationError, "unique"):
            ImageManifest.from_dict(disk_manifest(artifacts=[
                artifact(),
                artifact(role="partition-table", format="raw", compression="none", partition_id=None),
            ]))

    def test_rejects_invalid_hash_and_size(self):
        with self.assertRaisesRegex(ManifestValidationError, "sha256"):
            ImageManifest.from_dict(disk_manifest(artifacts=[
                artifact(sha256="not-a-hash"),
                artifact(
                    filename="partition-table.sfdisk",
                    role="partition-table",
                    format="raw",
                    compression="none",
                    partition_id=None,
                ),
            ]))
        with self.assertRaisesRegex(ManifestValidationError, "positive integer"):
            ImageManifest.from_dict(disk_manifest(source_size_bytes=True))

    def test_disk_image_requires_partition_table(self):
        with self.assertRaisesRegex(ManifestValidationError, "partition-table"):
            ImageManifest.from_dict(disk_manifest(artifacts=[artifact()]))

    def test_partition_image_cannot_include_disk_table(self):
        with self.assertRaisesRegex(ManifestValidationError, "Partition image"):
            ImageManifest.from_dict(disk_manifest(
                image_type="partition",
                partition_table="none",
                artifacts=[
                    artifact(
                        role="partition-table",
                        format="raw",
                        compression="none",
                        partition_id=None,
                    )
                ],
            ))

    def test_whole_disk_raw_artifact_is_supported(self):
        manifest = ImageManifest.from_dict(disk_manifest(artifacts=[
            artifact(
                filename="disk.raw.zst",
                role="disk-image",
                format="raw",
                compression="zstd",
                partition_id=None,
            ),
            artifact(
                filename="partition-table.sfdisk",
                role="partition-table",
                format="raw",
                compression="none",
                partition_id=None,
            ),
        ]))
        self.assertEqual(manifest.artifacts[0].role, "disk-image")

    def test_whole_disk_qcow2_artifact_is_supported(self):
        manifest = ImageManifest.from_dict(disk_manifest(artifacts=[
            artifact(
                filename="disk.qcow2", role="disk-image", format="qcow2",
                compression="none", partition_id=None,
            ),
            artifact(
                filename="partition-table.sfdisk", role="partition-table",
                format="raw", compression="none", partition_id=None,
            ),
        ]))
        self.assertEqual(manifest.artifacts[0].format, "qcow2")
        self.assertEqual(ImageManifest.from_json(manifest.to_json()), manifest)

    def test_qcow2_requires_uncompressed_whole_disk_artifact(self):
        for changes in (
            {"role": "logical-volume-image", "partition_id": None},
            {"compression": "gzip"},
        ):
            with self.subTest(changes=changes):
                value = artifact(
                    filename="disk.qcow2", role="disk-image", format="qcow2",
                    compression="none", partition_id=None,
                )
                value.update(changes)
                with self.assertRaises(ManifestValidationError):
                    ImageManifest.from_dict(disk_manifest(artifacts=[
                        value,
                        artifact(
                            filename="partition-table.sfdisk", role="partition-table",
                            format="raw", compression="none", partition_id=None,
                        ),
                    ]))

    def test_qcow2_partition_artifacts_are_rejected(self):
        value = artifact(
            filename="partition.qcow2", role="partition-image", format="qcow2",
            compression="none", partition_id="sda1",
        )
        with self.assertRaisesRegex(ManifestValidationError, "whole-disk artifact"):
            ImageManifest.from_dict({
                "schema_version": 1, "image_id": "partition-qcow2", "image_type": "partition",
                "source_size_bytes": 4096, "logical_sector_size": 512, "partition_table": "none",
                "artifacts": [value],
            })
    def test_qcow2_disk_role_is_rejected_in_partition_manifest(self):
        with self.assertRaises(ManifestValidationError):
            ImageManifest.from_dict({
                "schema_version": 1, "image_id": "partition-qcow2", "image_type": "partition",
                "source_size_bytes": 4096, "logical_sector_size": 512, "partition_table": "none",
                "artifacts": [artifact(
                    filename="partition.qcow2", role="disk-image", format="qcow2",
                    compression="none", partition_id=None,
                )],
            })

    def test_disk_manifest_requires_data_artifact(self):
        with self.assertRaisesRegex(ManifestValidationError, "data artifact"):
            ImageManifest.from_dict(disk_manifest(artifacts=[
                artifact(
                    filename="partition-table.sfdisk",
                    role="partition-table",
                    format="raw",
                    compression="none",
                    partition_id=None,
                )
            ]))

    def test_optional_age_encryption_metadata_round_trips(self):
        value = disk_manifest(artifacts=[
            artifact(filename="disk.raw.gz.age", role="disk-image", format="raw", compression="gzip", partition_id=None, encryption="age"),
            artifact(filename="partition-table.sfdisk", role="partition-table", format="raw", compression="none", partition_id=None),
        ])
        manifest = ImageManifest.from_dict(value)
        self.assertEqual(manifest.artifacts[0].encryption, "age")
        self.assertEqual(ImageManifest.from_json(manifest.to_json()), manifest)

    def test_optional_compression_level_round_trips(self):
        manifest = ImageManifest.from_dict(disk_manifest(artifacts=[
            artifact(filename="disk.raw.gz", role="disk-image", format="raw",
                     compression="gzip", partition_id=None, compression_level=1),
            artifact(filename="partition-table.sfdisk", role="partition-table",
                     format="raw", compression="none", partition_id=None),
        ]))
        self.assertEqual(manifest.artifacts[0].compression_level, 1)
        self.assertEqual(ImageManifest.from_json(manifest.to_json()), manifest)

    def test_rejects_compression_level_for_uncompressed_artifact(self):
        with self.assertRaisesRegex(ManifestValidationError, "Uncompressed"):
            ImageManifest.from_dict(disk_manifest(artifacts=[
                artifact(filename="disk.raw", role="disk-image", format="raw",
                         compression="none", partition_id=None, compression_level=3),
                artifact(filename="partition-table.sfdisk", role="partition-table",
                         format="raw", compression="none", partition_id=None),
            ]))

    def test_zstd_and_lz4_compression_levels_are_validated(self):
        for codec, level in (("zstd", 19), ("lz4", 12)):
            with self.subTest(codec=codec):
                manifest = ImageManifest.from_dict({
                    "schema_version": 1, "image_id": "codec-image", "image_type": "partition",
                    "source_size_bytes": 4096, "logical_sector_size": 512,
                    "partition_table": "none",
                    "artifacts": [artifact(filename=f"partition.img.{codec}", compression=codec, compression_level=level)],
                })
                self.assertEqual(manifest.artifacts[0].compression_level, level)
        for codec, level in (("zstd", 20), ("lz4", 13)):
            with self.subTest(codec=codec, invalid=level):
                with self.assertRaises(ManifestValidationError):
                    ImageManifest.from_dict({
                        "schema_version": 1, "image_id": "codec-image", "image_type": "partition",
                        "source_size_bytes": 4096, "logical_sector_size": 512,
                        "partition_table": "none",
                        "artifacts": [artifact(filename=f"partition.img.{codec}", compression=codec, compression_level=level)],
                    })

    def test_rejects_unknown_encryption_metadata(self):
        with self.assertRaisesRegex(ManifestValidationError, "encryption"):
            ImageManifest.from_dict(disk_manifest(artifacts=[
                artifact(filename="disk.raw.age", role="disk-image", format="raw", compression="none", partition_id=None, encryption="custom"),
                artifact(filename="partition-table.sfdisk", role="partition-table", format="raw", compression="none", partition_id=None),
            ]))

    def test_partition_manifest(self):
        manifest = ImageManifest.from_dict({
            "schema_version": 1,
            "image_id": "root-partition",
            "image_type": "partition",
            "source_size_bytes": 500000,
            "logical_sector_size": 512,
            "partition_table": "none",
            "artifacts": [artifact()],
        })
        self.assertEqual(manifest.artifacts[0].partition_id, "1")

    def test_logical_volume_manifest_with_storage_metadata_round_trips(self):
        manifest = ImageManifest.from_dict({
            "schema_version": 1,
            "image_id": "vg-root",
            "image_type": "logical_volume",
            "source_size_bytes": 800000,
            "logical_sector_size": 512,
            "partition_table": "none",
            "artifacts": [artifact(
                filename="lv-root.img.zst",
                role="logical-volume-image",
                partition_id=None,
                filesystem="xfs",
            )],
            "storage": {
                "schema_version": 1,
                "capture_scope": "logical_volume_bytes",
                "source_layer": "lvm_logical_volume",
                "lvm_vg_name": "vg0",
                "lvm_lv_name": "root",
                "lvm_lv_uuid": "lv-uuid",
                "dependencies": [{
                    "kind": "lvm_volume_group",
                    "identity": "vg-uuid",
                    "included_in_source_bytes": False,
                }],
            },
        })
        decoded = ImageManifest.from_json(manifest.to_json())
        self.assertEqual(decoded, manifest)
        self.assertEqual(decoded.storage["lvm_lv_uuid"], "lv-uuid")

    def test_logical_volume_manifest_requires_storage_provenance(self):
        value = {
            "schema_version": 1, "image_id": "lv-image", "image_type": "logical_volume",
            "source_size_bytes": 4096, "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [artifact(filename="lv.img", role="logical-volume-image",
                                   partition_id=None, filesystem="ext4")],
        }
        with self.assertRaisesRegex(ManifestValidationError, "require storage metadata"):
            ImageManifest.from_dict(value)

    def test_storage_metadata_rejects_unknown_or_unsafe_dependencies(self):
        base = {
            "schema_version": 1,
            "capture_scope": "logical_volume_bytes",
            "source_layer": "lvm_logical_volume",
        }
        value = {
            "schema_version": 1, "image_id": "lv-image", "image_type": "logical_volume",
            "source_size_bytes": 4096, "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [artifact(filename="lv.img", role="logical-volume-image",
                                   partition_id=None, filesystem="ext4")],
            "storage": {**base, "untrusted_command": "dd"},
        }
        with self.assertRaisesRegex(ManifestValidationError, "Unknown storage"):
            ImageManifest.from_dict(value)
        value["storage"] = {**base, "dependencies": [{
            "kind": "lvm_volume_group", "identity": "vg0",
            "included_in_source_bytes": "yes",
        }]}
        with self.assertRaisesRegex(ManifestValidationError, "must be boolean"):
            ImageManifest.from_dict(value)

    def test_storage_scope_must_match_image_type(self):
        value = {
            "schema_version": 1, "image_id": "partition-image", "image_type": "partition",
            "source_size_bytes": 4096, "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [artifact()],
            "storage": {
                "schema_version": 1, "capture_scope": "logical_volume_bytes",
                "source_layer": "lvm_logical_volume",
            },
        }
        with self.assertRaisesRegex(ManifestValidationError, "incompatible storage scope"):
            ImageManifest.from_dict(value)

    def test_btrfs_partition_storage_provenance_round_trips(self):
        value = {
            "schema_version": 1, "image_id": "btrfs-root", "image_type": "partition",
            "source_size_bytes": 8192, "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [artifact()],
            "storage": {
                "schema_version": 1, "capture_scope": "partition_bytes",
                "source_layer": "btrfs_filesystem", "btrfs_uuid": "fs-uuid", "btrfs_device_count": 1,
                "btrfs_subvolume_id": 256, "btrfs_subvolume_uuid": "subvol-uuid",
                "btrfs_parent_uuid": "parent-uuid", "btrfs_received_uuid": "received-uuid",
                "dependencies": [{
                    "kind": "btrfs_filesystem", "identity": "fs-uuid",
                    "included_in_source_bytes": True,
                }],
            },
        }
        manifest = ImageManifest.from_dict(value)
        self.assertEqual(ImageManifest.from_json(manifest.to_json()), manifest)
        self.assertEqual(manifest.storage["btrfs_subvolume_id"], 256)
        self.assertEqual(manifest.storage["btrfs_device_count"], 1)

    def test_btrfs_device_count_must_be_a_positive_integer_not_a_boolean(self):
        value = {
            "schema_version": 1, "image_id": "btrfs-root", "image_type": "partition",
            "source_size_bytes": 8192, "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [artifact()],
            "storage": {
                "schema_version": 1, "capture_scope": "partition_bytes",
                "source_layer": "btrfs_filesystem", "btrfs_device_count": True,
            },
        }
        with self.assertRaisesRegex(ManifestValidationError, "btrfs_device_count"):
            ImageManifest.from_dict(value)

    def test_btrfs_subvolume_id_must_be_an_integer_not_a_boolean(self):
        value = {
            "schema_version": 1, "image_id": "btrfs-root", "image_type": "partition",
            "source_size_bytes": 8192, "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [artifact()],
            "storage": {
                "schema_version": 1, "capture_scope": "partition_bytes",
                "source_layer": "btrfs_filesystem", "btrfs_subvolume_id": True,
            },
        }
        with self.assertRaisesRegex(ManifestValidationError, "non-negative integer"):
            ImageManifest.from_dict(value)

    def test_rejects_unknown_fields_and_invalid_schema(self):
        with self.assertRaisesRegex(ManifestValidationError, "Unknown"):
            ImageManifest.from_dict(disk_manifest(untrusted_command="dd"))
        with self.assertRaisesRegex(ManifestValidationError, "schema_version"):
            ImageManifest.from_dict(disk_manifest(schema_version=True))


    def test_stratis_filesystem_manifest_requires_identity_and_round_trips(self):
        value = {
            "schema_version": 1, "image_id": "stratis-data",
            "image_type": "stratis_filesystem", "source_size_bytes": 8 * 1024**3,
            "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [{
                "filename": "stratis-data.img.zst", "role": "stratis-filesystem-image",
                "format": "partclone", "compression": "zstd", "size_bytes": 4096,
                "sha256": "b" * 64, "filesystem": "xfs",
            }],
            "storage": {
                "schema_version": 1, "capture_scope": "stratis_filesystem_bytes",
                "source_layer": "stratis_filesystem", "dependencies": [{
                    "kind": "stratis_pool", "identity": "11111111-1111-1111-1111-111111111111",
                    "included_in_source_bytes": False,
                }],
                "stratis_pool_name": "pool-a", "stratis_pool_uuid": "11111111-1111-1111-1111-111111111111",
                "stratis_filesystem_name": "data", "stratis_filesystem_uuid": "22222222-2222-2222-2222-222222222222",
            },
        }
        manifest = ImageManifest.from_dict(value)
        self.assertEqual(manifest.image_type, "stratis_filesystem")
        self.assertEqual(ImageManifest.from_json(manifest.to_json()), manifest)

    def test_stratis_filesystem_manifest_rejects_invalid_uuid_and_pool_dependency(self):
        value = {
            "schema_version": 1, "image_id": "stratis-image",
            "image_type": "stratis_filesystem", "source_size_bytes": 4096,
            "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [{
                "filename": "stratis.img", "role": "stratis-filesystem-image",
                "format": "partclone", "compression": "none", "size_bytes": 4096,
                "sha256": "b" * 64, "filesystem": "xfs",
            }],
            "storage": {
                "schema_version": 1, "capture_scope": "stratis_filesystem_bytes",
                "source_layer": "stratis_filesystem",
                "stratis_pool_name": "pool-a", "stratis_pool_uuid": "not-a-uuid",
                "stratis_filesystem_name": "data",
                "stratis_filesystem_uuid": "22222222-2222-2222-2222-222222222222",
                "dependencies": [{
                    "kind": "stratis_pool", "identity": "not-a-uuid",
                    "included_in_source_bytes": False,
                }],
            },
        }
        with self.assertRaisesRegex(ManifestValidationError, "valid UUID"):
            ImageManifest.from_dict(value)
        value["storage"]["stratis_pool_uuid"] = "11111111-1111-1111-1111-111111111111"
        with self.assertRaisesRegex(ManifestValidationError, "matching external"):
            ImageManifest.from_dict(value)

    def test_stratis_filesystem_manifest_requires_partclone_xfs(self):
        value = {
            "schema_version": 1, "image_id": "stratis-image",
            "image_type": "stratis_filesystem", "source_size_bytes": 4096,
            "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [{
                "filename": "stratis.img", "role": "stratis-filesystem-image",
                "format": "raw", "compression": "none", "size_bytes": 4096,
                "sha256": "b" * 64, "filesystem": "xfs",
            }],
            "storage": {
                "schema_version": 1, "capture_scope": "stratis_filesystem_bytes",
                "source_layer": "stratis_filesystem",
                "stratis_pool_name": "pool-a", "stratis_pool_uuid": "11111111-1111-1111-1111-111111111111",
                "stratis_filesystem_name": "data",
                "stratis_filesystem_uuid": "22222222-2222-2222-2222-222222222222",
                "dependencies": [{
                    "kind": "stratis_pool", "identity": "11111111-1111-1111-1111-111111111111",
                    "included_in_source_bytes": False,
                }],
            },
        }
        with self.assertRaisesRegex(ManifestValidationError, "Partclone XFS"):
            ImageManifest.from_dict(value)

    def test_stratis_filesystem_manifest_rejects_missing_identity(self):
        value = {
            "schema_version": 1, "image_id": "stratis-data",
            "image_type": "stratis_filesystem", "source_size_bytes": 4096,
            "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [{
                "filename": "stratis-data.img", "role": "stratis-filesystem-image",
                "format": "partclone", "compression": "none", "size_bytes": 4096,
                "sha256": "b" * 64, "filesystem": "xfs",
            }],
            "storage": {
                "schema_version": 1, "capture_scope": "stratis_filesystem_bytes",
                "source_layer": "stratis_filesystem", "dependencies": [],
                "stratis_pool_name": "pool-a", "stratis_filesystem_name": "data",
                "stratis_filesystem_uuid": "22222222-2222-2222-2222-222222222222",
            },
        }
        with self.assertRaisesRegex(ManifestValidationError, "stratis_pool_uuid"):
            ImageManifest.from_dict(value)


if __name__ == "__main__":
    unittest.main()
