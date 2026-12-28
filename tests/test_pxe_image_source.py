from __future__ import annotations

import hashlib
import json
import unittest
from unittest.mock import patch

from feclora.network.pxe_image_source import (
    PXEImageSourceError, load_pxe_image_sidecar, load_pxe_image_sidecar_details,
)


class _Response:
    status = 200

    def __init__(self, data: bytes):
        self.data = data
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, maximum: int) -> bytes:
        return self.data[:maximum]


class _Opener:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.urls = []

    def open(self, request, timeout):
        self.urls.append(request.full_url)
        return _Response(next(self.responses))


class PXEImageSourceTests(unittest.TestCase):
    def manifest(self):
        return json.dumps({
            "schema_version": 1, "image_id": "fedora", "image_type": "disk",
            "source_size_bytes": 512, "logical_sector_size": 512,
            "partition_table": "none",
            "artifacts": [
                {"filename": "fedora.ptable", "role": "partition-table", "format": "raw",
                 "compression": "none", "size_bytes": 1, "sha256": "0" * 64},
                {"filename": "fedora.raw", "role": "disk-image", "format": "raw",
                 "compression": "none", "size_bytes": 512, "sha256": "0" * 64},
            ],
        }, sort_keys=True, separators=(",", ":")).encode()

    def job(self):
        return {
            "schema_version": 2,
            "job_id": "3b241101-e2bb-4255-8caf-4136c566a962",
            "operation": "restore", "image_id": "fedora",
            "target_type": "disk", "authorized_clients": [],
            "network_interface": "auto", "transport": "unicast",
            "start_policy": "automatic", "expected_clients": None,
            "start_deadline": None, "repository_id": "nas-images",
            "boot_method": "pxe", "confirm_destructive": True,
            "admission_mode": "unattended", "max_clients": 12,
            "max_duration_seconds": 300,
        }

    def test_fetches_sibling_files_and_validates_manifest_digest(self):
        manifest = self.manifest()
        sidecar = json.dumps({
            "schema_version": 1,
            "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            "job": self.job(),
        }).encode()
        opener = _Opener([manifest, sidecar])
        with patch("feclora.network.pxe_image_source.build_opener", return_value=opener):
            result = load_pxe_image_sidecar(
                "https://images.example/release/fedora.manifest.json", "fedora",
            )
        self.assertEqual(result["image_id"], "fedora")
        self.assertEqual(opener.urls, [
            "https://images.example/release/fedora.manifest.json",
            "https://images.example/release/fedora.answer.json",
        ])

    def test_returns_exact_manifest_digest_for_repository_binding(self):
        manifest = self.manifest()
        sidecar = json.dumps({
            "schema_version": 1,
            "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            "job": self.job(),
        }).encode()
        opener = _Opener([manifest, sidecar])
        with patch("feclora.network.pxe_image_source.build_opener", return_value=opener):
            job, digest = load_pxe_image_sidecar_details(
                "https://images.example/fedora.manifest.json", "fedora",
            )
        self.assertEqual(job["image_id"], "fedora")
        self.assertEqual(digest, hashlib.sha256(manifest).hexdigest())

    def test_rejects_non_sibling_or_unsafe_manifest_urls(self):
        for url in (
            "https://images.example/fedora.json",
            "https://user:pass@images.example/fedora.manifest.json",
            "https://images.example/fedora.manifest.json?token=x",
            "https://images.example/fedora.manifest.json#fragment",
        ):
            with self.subTest(url=url), self.assertRaises(PXEImageSourceError):
                load_pxe_image_sidecar(url, "fedora")

    def test_rejects_mismatched_sidecar(self):
        manifest = self.manifest()
        sidecar = json.dumps({
            "schema_version": 1, "manifest_sha256": "0" * 64,
            "job": self.job(),
        }).encode()
        opener = _Opener([manifest, sidecar])
        with patch("feclora.network.pxe_image_source.build_opener", return_value=opener):
            with self.assertRaisesRegex(PXEImageSourceError, "manifest digest"):
                load_pxe_image_sidecar(
                    "https://images.example/fedora.manifest.json", "fedora",
                )


if __name__ == "__main__":
    unittest.main()
