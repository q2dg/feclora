"""Deterministic adversarial and cross-component contract tests.

These tests use generated input corpora rather than an optional property-testing
dependency, so the invariants run in the normal validation environment.
"""
from __future__ import annotations

import json
import unittest

from feclora.deployment.job import DeploymentJob
from feclora.network.pxe_answer import PXEAnswerError, parse_pxe_answer, validate_pxe_answer
from feclora.storage.image_manifest import ImageManifest, ManifestValidationError
from feclora.storage.partition_layout import PartitionLayoutError, plan_proportional_gpt_layout


def valid_pxe_answer() -> dict[str, object]:
    return {
        "schema_version": 2,
        "job_id": "3b241101-e2bb-4255-8caf-4136c566a962",
        "operation": "restore",
        "image_id": "fedora-workstation",
        "target_type": "disk",
        "authorized_clients": [],
        "network_interface": "auto",
        "transport": "unicast",
        "start_policy": "automatic",
        "expected_clients": None,
        "start_deadline": None,
        "repository_id": "nas-images",
        "confirm_destructive": True, "boot_method": "pxe",
        "admission_mode": "unattended", "max_clients": 10,
        "max_duration_seconds": 300, "source_size_bytes": 1000000,
        "logical_sector_size": 512,
    }


def valid_partition_manifest(size_bytes: int, digest: str = "a" * 64) -> dict[str, object]:
    return {
        "schema_version": 1,
        "image_id": "generated-image",
        "image_type": "partition",
        "source_size_bytes": max(size_bytes, 4096),
        "logical_sector_size": 512,
        "partition_table": "none",
        "artifacts": [{
            "filename": "partition.img",
            "role": "partition-image",
            "format": "partclone",
            "compression": "zstd",
            "size_bytes": size_bytes,
            "sha256": digest,
            "partition_id": "1",
            "filesystem": "ext4",
        }],
    }


class GeneratedInvariantTests(unittest.TestCase):
    def test_manifest_round_trip_for_generated_valid_artifacts(self):
        sizes = (1, 2, 511, 512, 513, 4095, 4096, 4097, 65535, 1024 * 1024)
        for index, size in enumerate(sizes):
            with self.subTest(size=size):
                digest = f"{index:064x}"
                manifest = ImageManifest.from_dict(valid_partition_manifest(size, digest))
                self.assertEqual(ImageManifest.from_json(manifest.to_json()), manifest)
                self.assertEqual(manifest.artifacts[0].size_bytes, size)

    def test_manifest_rejects_generated_type_confusions_and_digest_corruption(self):
        for invalid_size in (True, False, 0, -1, 1.5, "512", None):
            with self.subTest(size=invalid_size):
                value = valid_partition_manifest(512)
                value["artifacts"][0]["size_bytes"] = invalid_size
                with self.assertRaises(ManifestValidationError):
                    ImageManifest.from_dict(value)
        for digest in ("A" * 64, "g" * 64, "a" * 63, "a" * 65, ""):
            with self.subTest(digest=digest):
                with self.assertRaises(ManifestValidationError):
                    ImageManifest.from_dict(valid_partition_manifest(512, digest))

    def test_pxe_identifier_boundary_corpus(self):
        for length in (1, 2, 47, 48):
            answer = valid_pxe_answer()
            answer["repository_id"] = "a" * length
            self.assertEqual(validate_pxe_answer(answer)["repository_id"], "a" * length)
        for length in (0, 49, 50):
            answer = valid_pxe_answer()
            answer["repository_id"] = "a" * length
            with self.subTest(repository_length=length), self.assertRaises(PXEAnswerError):
                validate_pxe_answer(answer)
        for length in (1, 64, 128):
            answer = valid_pxe_answer()
            answer["image_id"] = "i" + "a" * (length - 1)
            self.assertEqual(validate_pxe_answer(answer)["image_id"], answer["image_id"])
        answer = valid_pxe_answer()
        answer["image_id"] = "i" * 129
        with self.assertRaises(PXEAnswerError):
            validate_pxe_answer(answer)

    def test_proportional_layout_preserves_invariants_across_target_sizes(self):
        partitions = [
            {"node": "/dev/source1", "start": 2048, "size": 2_000_000,
             "type": "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"},
            {"node": "/dev/source2", "start": 2_100_000, "size": 6_000_000,
             "type": "0fc63daf-8483-4772-8e79-3d69d8477de4"},
        ]
        minimums = {
            "/dev/source1": 2_000_000 * 512,
            "/dev/source2": 1024 * 1024 * 1024,
        }
        filesystems = {"/dev/source1": "vfat", "/dev/source2": "ext4"}
        for target_bytes in (4_000_000_000, 4_500_000_256, 5_000_000_000, 6_000_000_000):
            with self.subTest(target_bytes=target_bytes):
                plan = plan_proportional_gpt_layout(
                    partitions, source_size_bytes=8_499_999_744,
                    target_size_bytes=target_bytes, sector_size=512,
                    partition_table_type="gpt", minimum_sizes_bytes=minimums,
                    filesystem_types=filesystems,
                )
                self.assertEqual([item.start_sector for item in plan], [2048, 2_100_000])
                self.assertTrue(all(item.size_sectors <= source["size"]
                                    for item, source in zip(plan, partitions)))
                self.assertTrue(all(left.end_sector < right.start_sector
                                    for left, right in zip(plan, plan[1:])))
                self.assertGreaterEqual(plan[-1].size_sectors * 512, minimums["/dev/source2"])
                self.assertLessEqual(plan[-1].end_sector, target_bytes // 512 - 34)

    def test_proportional_layout_rejects_generated_overlapping_source_geometry(self):
        partitions = [
            {"node": "/dev/source1", "start": 2048, "size": 2_000_000,
             "type": "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"},
            {"node": "/dev/source2", "start": 2_001_000, "size": 6_000_000,
             "type": "0fc63daf-8483-4772-8e79-3d69d8477de4"},
        ]
        with self.assertRaises(PartitionLayoutError):
            plan_proportional_gpt_layout(
                partitions, source_size_bytes=8_499_999_744,
                target_size_bytes=5_000_000_000, sector_size=512,
                partition_table_type="gpt",
                minimum_sizes_bytes={"/dev/source1": 2_000_000 * 512,
                                     "/dev/source2": 1024 * 1024 * 1024},
                filesystem_types={"/dev/source1": "vfat", "/dev/source2": "ext4"},
            )


class CrossComponentContractTests(unittest.TestCase):
    def test_shared_deployment_job_round_trips_through_pxe_answer_parser(self):
        document = {
            "schema_version": 2,
            "job_id": "3b241101-e2bb-4255-8caf-4136c566a962",
            "operation": "restore",
            "image_id": "fedora-workstation",
            "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56"],
            "network_interface": "enp1s0",
            "transport": "unicast",
            "start_policy": "automatic",
            "expected_clients": None,
            "start_deadline": None,
            "repository_id": "nas-images",
            "confirm_destructive": True,
            "target_bindings": {
                "52:54:00:12:34:56": {"wwn": "wwn-client-1", "serial": None},
            },
        }
        job = DeploymentJob.from_dict(document)
        serialized = json.dumps(job.to_dict())
        parsed = parse_pxe_answer(serialized)
        self.assertEqual(parsed, job.to_dict())

    def test_pxe_parser_rejects_shared_job_that_violates_restore_policy(self):
        document = {
            "schema_version": 2,
            "job_id": "3b241101-e2bb-4255-8caf-4136c566a962",
            "operation": "restore",
            "image_id": "fedora-workstation",
            "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56"],
            "network_interface": "enp1s0",
            "transport": "unicast",
            "start_policy": "automatic",
            "expected_clients": None,
            "start_deadline": None,
            "repository_id": "nas-images",
            "confirm_destructive": True,
            "target_bindings": {
                "52:54:00:12:34:56": {"wwn": "wwn-client-1", "serial": None},
            },
        }
        document["operation"] = "capture"
        with self.assertRaises(PXEAnswerError):
            parse_pxe_answer(json.dumps(document))


if __name__ == "__main__":
    unittest.main()
