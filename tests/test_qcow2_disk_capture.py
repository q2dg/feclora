import tempfile
from dataclasses import replace
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from feclora.storage.image_manifest import ImageManifest
from feclora.storage.qcow2_disk_capture import QCOW2CaptureError, capture_qcow2_disk


class QCOW2DiskCaptureTests(unittest.TestCase):
    def test_rejects_path_like_image_identifier_before_conversion(self):
        with tempfile.TemporaryDirectory() as repository:
            with patch("feclora.storage.qcow2_disk_capture.convert_block_device_to_qcow2") as convert:
                with self.assertRaisesRegex(QCOW2CaptureError, "safe identifier"):
                    capture_qcow2_disk("/dev/fake", "../outside", repository)
            convert.assert_not_called()

    def test_optional_passphrase_encrypts_qcow2_and_partition_metadata(self):
        with tempfile.TemporaryDirectory() as repository:
            def convert(_source, output, **_kwargs):
                Path(output).write_bytes(b"verified qcow2")
                return {"virtual_size_bytes": 4096, "logical_sector_size": 512,
                        "file_size_bytes": len(b"verified qcow2")}

            def runner(command, **_kwargs):
                if command[0] == "/usr/bin/lsblk":
                    return SimpleNamespace(stdout="4096 512 gpt\\n")
                if command[0] == "/usr/bin/sfdisk":
                    return SimpleNamespace(stdout="label: gpt\\nunit: sectors\\n")
                self.fail(f"unexpected command: {command}")

            def encrypt(path, artifact, passphrase):
                self.assertEqual(passphrase, "one-shot secret")
                encrypted = Path(str(path) + ".age")
                Path(path).rename(encrypted)
                return replace(artifact, filename=encrypted.name,
                               size_bytes=encrypted.stat().st_size,
                               sha256="b" * 64, encryption="age")

            with patch("feclora.storage.qcow2_disk_capture.convert_block_device_to_qcow2", side_effect=convert), \\
                 patch("feclora.storage.qcow2_disk_capture.shutil.which",
                       side_effect=lambda name: {"lsblk": "/usr/bin/lsblk", "sfdisk": "/usr/bin/sfdisk",
                                                 "age": "/usr/bin/age"}.get(name)), \\
                 patch("feclora.storage.qcow2_disk_capture.privileged_argv", side_effect=lambda command: command), \\
                 patch("feclora.storage.image_security.encrypt_artifact_with_passphrase", side_effect=encrypt) as encrypt_mock:
                manifest = capture_qcow2_disk(
                    "/dev/fake", "encrypted-qcow2", repository,
                    age_passphrase="one-shot secret", runner=runner,
                )

            self.assertEqual(encrypt_mock.call_count, 2)
            self.assertTrue(all(item.encryption == "age" for item in manifest.artifacts))
            self.assertTrue(all(item.filename.endswith(".age") for item in manifest.artifacts))
            self.assertTrue(all((Path(repository) / item.filename).is_file() for item in manifest.artifacts))
            saved = ImageManifest.from_json(
                (Path(repository) / "encrypted-qcow2.manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(saved, manifest)

    def test_capture_publishes_qcow2_as_a_normal_disk_image_set(self):
        with tempfile.TemporaryDirectory() as repository:
            def convert(_source, output, **_kwargs):
                Path(output).write_bytes(b"verified qcow2")
                return {
                    "virtual_size_bytes": 4096,
                    "logical_sector_size": 512,
                    "file_size_bytes": len(b"verified qcow2"),
                }

            def runner(command, **_kwargs):
                if command[0] == "/usr/bin/lsblk":
                    return SimpleNamespace(stdout="4096 512 gpt\n")
                if command[0] == "/usr/bin/sfdisk":
                    return SimpleNamespace(stdout="label: gpt\nunit: sectors\n")
                self.fail(f"unexpected command: {command}")

            with patch("feclora.storage.qcow2_disk_capture.convert_block_device_to_qcow2", side_effect=convert), \
                 patch("feclora.storage.qcow2_disk_capture.shutil.which",
                       side_effect=lambda name: {"lsblk": "/usr/bin/lsblk", "sfdisk": "/usr/bin/sfdisk"}.get(name)), \
                 patch("feclora.storage.qcow2_disk_capture.privileged_argv", side_effect=lambda command: command):
                manifest = capture_qcow2_disk("/dev/fake", "qcow2-image", repository, runner=runner)

            self.assertEqual(manifest.image_type, "disk")
            disk = next(item for item in manifest.artifacts if item.role == "disk-image")
            self.assertEqual(disk.format, "qcow2")
            self.assertEqual(disk.compression, "none")
            self.assertTrue((Path(repository) / disk.filename).is_file())
            saved = ImageManifest.from_json(
                (Path(repository) / "qcow2-image.manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(saved, manifest)
            self.assertTrue((Path(repository) / "qcow2-image.sfdisk").is_file())


if __name__ == "__main__":
    unittest.main()
