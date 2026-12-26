import os
import tempfile
import unittest
from unittest.mock import patch

from feclora.storage.image_manifest import ImageArtifact
from feclora.storage.logical_volume_image_capture import (
    LogicalVolumeImageCaptureError,
    capture_logical_volume_image,
)


def make_inventory():
    return {
        "devices": [{
            "path": "/dev/vg/root", "type": "lvm", "size_bytes": 4096,
            "logical_sector_size": 512, "filesystem": "ext4",
            "major_minor": "253:4", "children": [],
        }],
        "volume_topology": {
            "status": "available",
            "volume_groups": [{
                "name": "vg", "status": "healthy",
                "logical_volumes": [{
                    "path": "/dev/vg/root", "size_bytes": 4096,
                    "major_minor": "253:4", "hidden": False,
                    "snapshot": False, "health": None,
                }],
            }],
        },
    }


def make_plan(blockers=None):
    return {
        "source": {
            "path": "/dev/vg/root", "type": "logical_volume",
            "size_bytes": 4096, "filesystem": "ext4",
        },
        "manifest_storage": {
            "schema_version": 1,
            "capture_scope": "logical_volume_bytes",
            "source_layer": "lvm_logical_volume",
            "lvm_vg_name": "vg", "lvm_lv_name": "root",
            "dependencies": [{
                "kind": "lvm_volume_group", "identity": "vg",
                "included_in_source_bytes": False,
            }],
        },
        "blockers": blockers or [],
    }


class LogicalVolumeImageCaptureTests(unittest.TestCase):
    def test_creates_manifest_backed_logical_volume_image(self):
        with tempfile.TemporaryDirectory() as repository:
            def capture(_source, _filesystem, stage, filename, *_args, **_kwargs):
                with open(os.path.join(stage, filename), "wb") as stream:
                    stream.write(b"image")
                return ImageArtifact(
                    filename=filename, role="logical-volume-image",
                    format="raw", compression="none", size_bytes=5,
                    sha256="a" * 64,
                )

            with patch(
                "feclora.storage.logical_volume_image_capture.plan_storage_capture",
                return_value=make_plan(),
            ), patch(
                "feclora.storage.logical_volume_image_capture.capture_logical_volume",
                side_effect=capture,
            ):
                manifest = capture_logical_volume_image(
                    "/dev/vg/root", "root-image", repository, make_inventory(),
                )
            self.assertEqual(manifest.image_type, "logical_volume")
            self.assertEqual(manifest.artifacts[0].role, "logical-volume-image")
            self.assertEqual(manifest.storage["lvm_vg_name"], "vg")
            self.assertTrue(os.path.isfile(os.path.join(repository, "root-image.img")))
            self.assertTrue(os.path.isfile(os.path.join(repository, "root-image.manifest.json")))

    def test_symmetric_age_passphrase_encrypts_lvm_artifact(self):
        import hashlib
        from dataclasses import replace
        from pathlib import Path
        with tempfile.TemporaryDirectory() as repository:
            def capture(_source, _filesystem, stage, filename, *_args, **_kwargs):
                Path(stage, filename).write_bytes(b"plain")
                return ImageArtifact(filename, "logical-volume-image", "raw", "none", 5, "a" * 64)
            def encrypt(path, artifact, passphrase, **_kwargs):
                self.assertEqual(passphrase, "lvm symmetric secret")
                encrypted = Path(path + ".age")
                encrypted.write_bytes(b"cipher")
                Path(path).unlink()
                return replace(artifact, filename=encrypted.name, size_bytes=6, sha256=hashlib.sha256(b"cipher").hexdigest(), encryption="age")
            with patch("feclora.storage.logical_volume_image_capture.plan_storage_capture", return_value=make_plan()), patch(
                "feclora.storage.logical_volume_image_capture.capture_logical_volume", side_effect=capture
            ), patch("feclora.storage.logical_volume_image_capture.preflight_image_security"), patch(
                "feclora.storage.logical_volume_image_capture.encrypt_artifact_with_passphrase", side_effect=encrypt
            ):
                manifest = capture_logical_volume_image(
                    "/dev/vg/root", "encrypted-lv", repository, make_inventory(),
                    age_passphrase="lvm symmetric secret",
                )
            self.assertEqual(manifest.artifacts[0].encryption, "age")
            self.assertTrue(Path(repository, "encrypted-lv.img.age").is_file())
    def test_rejects_blocked_storage_plan_before_capture(self):
        with tempfile.TemporaryDirectory() as repository:
            with patch(
                "feclora.storage.logical_volume_image_capture.plan_storage_capture",
                return_value=make_plan(["volume group is incomplete"]),
            ), patch(
                "feclora.storage.logical_volume_image_capture.capture_logical_volume",
            ) as capture:
                with self.assertRaisesRegex(LogicalVolumeImageCaptureError, "incomplete"):
                    capture_logical_volume_image(
                        "/dev/vg/root", "root-image", repository, make_inventory(),
                    )
                capture.assert_not_called()

    def test_rejects_path_traversal_in_image_id(self):
        with tempfile.TemporaryDirectory() as repository:
            with self.assertRaisesRegex(LogicalVolumeImageCaptureError, "filename-compatible"):
                capture_logical_volume_image(
                    "/dev/vg/root", "../escape", repository, make_inventory(),
                )

    def test_geometry_uses_lsblk_alias_even_when_lvm_path_differs(self):
        with tempfile.TemporaryDirectory() as repository:
            inventory = make_inventory()
            inventory["volume_topology"]["volume_groups"][0]["logical_volumes"][0]["path"] = "/dev/mapper/vg-root"
            def capture(_source, _filesystem, stage, filename, *_args, **_kwargs):
                with open(os.path.join(stage, filename), "wb") as stream:
                    stream.write(b"image")
                return ImageArtifact(
                    filename=filename, role="logical-volume-image",
                    format="raw", compression="none", size_bytes=5,
                    sha256="a" * 64,
                )
            with patch(
                "feclora.storage.logical_volume_image_capture.plan_storage_capture",
                return_value=make_plan(),
            ), patch(
                "feclora.storage.logical_volume_image_capture.capture_logical_volume",
                side_effect=capture,
            ):
                manifest = capture_logical_volume_image(
                    "/dev/vg/root", "root-image", repository, inventory,
                )
            self.assertEqual(manifest.image_type, "logical_volume")

    def test_rejects_unknown_logical_sector_size(self):
        with tempfile.TemporaryDirectory() as repository:
            inventory = make_inventory()
            inventory["devices"][0]["logical_sector_size"] = None
            with patch(
                "feclora.storage.logical_volume_image_capture.plan_storage_capture",
                return_value=make_plan(),
            ):
                with self.assertRaisesRegex(LogicalVolumeImageCaptureError, "sector size"):
                    capture_logical_volume_image(
                        "/dev/vg/root", "root-image", repository, inventory,
                    )


if __name__ == "__main__":
    unittest.main()
