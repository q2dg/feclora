from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from feclora.storage.pxe_sidecar_reader import (
    discover_repository_pxe_sidecars, read_repository_pxe_sidecar,
)


class PXESidecarRepositoryReaderTests(unittest.TestCase):
    def test_reads_sibling_control_files_from_managed_filesystem_repository(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "image.manifest.json").write_bytes(b"manifest")
            (root / "image.answer.json").write_bytes(b"answer")

            class EmptyS3:
                def list(self):
                    return []

            def context(params, *, write):
                self.assertEqual(params, {"repository_id": "nas"})
                self.assertFalse(write)
                from contextlib import nullcontext
                return nullcontext(root)

            def reader(path, *, maximum, description):
                self.assertLessEqual(path.stat().st_size, maximum)
                return path.read_bytes()

            result = read_repository_pxe_sidecar(
                "nas", "image", filesystem_context=context,
                s3_manager_factory=EmptyS3, file_reader=reader,
            )
        self.assertEqual(result, (b"manifest", b"answer"))

    def test_reads_only_manifest_and_sidecar_objects_from_s3(self):
        calls = []

        class S3Repository:
            def download_small_object(self, name, *, max_bytes):
                calls.append((name, max_bytes))
                return name.encode()

        class S3Manager:
            def list(self):
                return [{"id": "bucket"}]

            def acquire_usage_lock(self, identifier):
                if identifier != "bucket":
                    raise AssertionError("unexpected S3 repository ID")
                return os.open(os.devnull, os.O_RDONLY)

            def repository(self, identifier):
                if identifier != "bucket":
                    raise AssertionError("unexpected S3 repository ID")
                return S3Repository()

        result = read_repository_pxe_sidecar(
            "bucket", "image", filesystem_context=Mock(),
            s3_manager_factory=S3Manager, file_reader=Mock(),
        )
        self.assertEqual(result, (b"image/image.manifest.json", b"image/image.answer.json"))
        self.assertEqual([item[0] for item in calls], [
            "image/image.manifest.json", "image/image.answer.json",
        ])
        self.assertTrue(all(item[1] > 0 for item in calls))

    def test_discovers_filesystem_sidecar_without_an_image_id(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "image-a.manifest.json").write_bytes(b"manifest-a")
            (root / "image-a.answer.json").write_bytes(b"answer-a")
            (root / "image-b.manifest.json").write_bytes(b"manifest-b")

            class EmptyS3:
                def list(self):
                    return []

            from contextlib import nullcontext
            def reader(path, *, maximum, description):
                return path.read_bytes()

            result = discover_repository_pxe_sidecars(
                ["nas"],
                filesystem_context=lambda *args, **kwargs: nullcontext(root),
                s3_manager_factory=EmptyS3,
                file_reader=reader,
            )
        self.assertEqual(result, [("nas", "image-a", b"manifest-a", b"answer-a")])

    def test_does_not_follow_repository_control_file_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = root / "outside"
            outside.write_bytes(b"secret")
            (root / "image.manifest.json").symlink_to(outside)
            (root / "image.answer.json").write_bytes(b"answer")

            class EmptyS3:
                def list(self):
                    return []

            from contextlib import nullcontext
            with self.assertRaises(Exception):
                read_repository_pxe_sidecar(
                    "nas", "image",
                    filesystem_context=lambda *args, **kwargs: nullcontext(root),
                    s3_manager_factory=EmptyS3,
                    file_reader=lambda path, **kwargs: __import__(
                        "feclora.api", fromlist=["_read_pxe_control_file"]
                    )._read_pxe_control_file(path, **kwargs),
                )


if __name__ == "__main__":
    unittest.main()
