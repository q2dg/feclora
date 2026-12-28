from __future__ import annotations

import hashlib
import json
import unittest

from feclora.network.pxe_sidecar import PXEImageSidecarError, parse_pxe_image_sidecar


class PXEImageSidecarTests(unittest.TestCase):
    JOB_ID = "3b241101-e2bb-4255-8caf-4136c566a962"

    def job(self):
        return {
            "schema_version": 2, "job_id": self.JOB_ID, "operation": "restore",
            "image_id": "fedora", "target_type": "disk",
            "authorized_clients": [], "network_interface": "auto",
            "transport": "unicast", "start_policy": "automatic",
            "expected_clients": None, "start_deadline": None,
            "repository_id": "nas-images", "boot_method": "pxe",
            "confirm_destructive": True, "admission_mode": "unattended",
            "max_clients": 12, "max_duration_seconds": 300,
        }

    def manifest(self, image_id="fedora"):
        return json.dumps({
            "schema_version": 1, "image_id": image_id, "image_type": "disk",
            "source_size_bytes": 512, "logical_sector_size": 512,
            "partition_table": "none",
            "artifacts": [
                {"filename": "fedora.ptable", "role": "partition-table", "format": "raw",
                 "compression": "none", "size_bytes": 1, "sha256": "0" * 64},
                {"filename": "fedora.raw", "role": "disk-image", "format": "raw",
                 "compression": "none", "size_bytes": 512, "sha256": "0" * 64},
            ],
        }, sort_keys=True, separators=(",", ":")).encode()

    def sidecar(self, manifest):
        return json.dumps({
            "schema_version": 1,
            "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            "job": self.job(),
        }).encode()

    def test_accepts_answer_bound_to_exact_manifest_bytes(self):
        manifest = self.manifest()
        result = parse_pxe_image_sidecar(self.sidecar(manifest), manifest, "fedora")
        self.assertEqual(result["job_id"], self.JOB_ID)
        self.assertEqual(result["image_id"], "fedora")

    def test_rejects_changed_manifest(self):
        manifest = self.manifest()
        with self.assertRaisesRegex(PXEImageSidecarError, "manifest digest"):
            parse_pxe_image_sidecar(self.sidecar(manifest), manifest + b" ", "fedora")

    def test_rejects_wrong_image_id(self):
        manifest = self.manifest()
        with self.assertRaisesRegex(PXEImageSidecarError, "image_id"):
            parse_pxe_image_sidecar(self.sidecar(manifest), manifest, "other")

    def test_rejects_invalid_schema_and_duplicate_keys(self):
        manifest = self.manifest()
        for raw in (
            b'{"schema_version":2,"manifest_sha256":"x","job":{}}',
            b'{"schema_version":1,"schema_version":1,"manifest_sha256":"x","job":{}}',
        ):
            with self.subTest(raw=raw), self.assertRaises(PXEImageSidecarError):
                parse_pxe_image_sidecar(raw, manifest, "fedora")

    def test_rejects_sidecar_over_shared_answer_size_limit(self):
        manifest = self.manifest()
        with self.assertRaisesRegex(PXEImageSidecarError, "invalid size"):
            parse_pxe_image_sidecar(b" " * (64 * 1024 + 1), manifest, "fedora")

    def test_rejects_non_pxe_boot_job(self):
        manifest = self.manifest()
        job = self.job()
        job["boot_method"] = "iso"
        job["authorized_clients"] = ["02:00:00:00:00:01"]
        job["network_interface"] = "eth0"
        job["start_policy"] = "manual"
        job.pop("admission_mode")
        job.pop("max_clients")
        job.pop("max_duration_seconds")
        raw = json.dumps({
            "schema_version": 1, "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            "job": job,
        }).encode()
        with self.assertRaisesRegex(PXEImageSidecarError, "explicitly confirmed automatic image restore"):
            parse_pxe_image_sidecar(raw, manifest, "fedora")
    def test_rejects_non_unattended_or_non_restore_jobs(self):
        manifest = self.manifest()
        job = self.job()
        job["operation"] = "save"
        raw = json.dumps({
            "schema_version": 1, "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            "job": job,
        }).encode()
        with self.assertRaisesRegex(PXEImageSidecarError, "invalid"):
            parse_pxe_image_sidecar(raw, manifest, "fedora")
