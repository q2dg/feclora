import base64
from contextlib import contextmanager
import hashlib
import io
import json
import stat
import struct
import sys
from types import SimpleNamespace
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from feclora.storage import image_browser


class FakeGuestFS:
    def __init__(self, **kwargs):
        self.options = kwargs
        self.drive_options = None
        self.mounted = None
        self.closed = False

    def add_drive_opts(self, path, **kwargs):
        self.drive_options = (path, kwargs)

    def launch(self):
        pass

    def list_partitions(self):
        return ["/dev/sda1"]

    def list_filesystems(self):
        return {"/dev/sda1": "ext4"}

    def mount_ro(self, device, mountpoint):
        self.mounted = (device, mountpoint)

    def lstat(self, path):
        entries = {
            "/": {"mode": stat.S_IFDIR | 0o755, "size": 0},
            "/docs": {"mode": stat.S_IFDIR | 0o755, "size": 0},
            "/hello.txt": {"mode": stat.S_IFREG | 0o644, "size": 5},
            "/link": {"mode": stat.S_IFLNK | 0o777, "size": 4},
            "/docs/nested.txt": {"mode": stat.S_IFREG | 0o644, "size": 3},
        }
        return entries[path]

    def ls(self, path):
        return ["docs", "hello.txt", "link"] if path == "/" else ["nested.txt"]

    def download(self, path, destination):
        Path(destination).write_bytes(b"hello")

    def shutdown(self):
        pass

    def close(self):
        self.closed = True


class ImageBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repository = Path(self.temp.name)
        self.manifest_path = self.repository / "image.manifest.json"
        manifest = {
            "schema_version": 1,
            "image_id": "image",
            "image_type": "disk",
            "source_size_bytes": 4096,
            "logical_sector_size": 512,
            "partition_table": "gpt",
            "artifacts": [
                {"filename": "disk.raw", "role": "disk-image", "format": "raw",
                 "compression": "none", "size_bytes": 4096, "sha256": "a" * 64},
                {"filename": "table.sfdisk", "role": "partition-table", "format": "raw",
                 "compression": "none", "size_bytes": 1, "sha256": "b" * 64},
            ],
        }
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        self.image_path = self.repository / "prepared.raw"
        self.image_path.write_bytes(b"image")

    def _browse(self, *, path="/", download=False, session_id=None, expected_partition_selector=None):
        fake = FakeGuestFS()
        module = types.ModuleType("guestfs")
        module.GuestFS = lambda **kwargs: fake
        with patch.dict(sys.modules, {"guestfs": module}), patch(
            "feclora.storage.image_browser._prepare_image",
            return_value=(self.image_path, "raw"),
        ), patch("feclora.storage.image_browser._CACHE_PARENT", self.repository / "cache"):
            result = image_browser.browse_image(
                self.manifest_path, self.repository, 1, path, download=download,
                session_id=session_id, expected_partition_selector=expected_partition_selector,
            )
        return result, fake

    def test_browses_selected_partition_from_whole_disk_bundle(self):
        manifest = {
            "schema_version": 1, "image_id": "image", "image_type": "disk",
            "source_size_bytes": 4096, "logical_sector_size": 512,
            "partition_table": "gpt",
            "partitions": [{
                "number": 1, "start_lba": 1, "size_lba": 2,
                "type": "83", "filesystem": "ext4",
            }],
            "artifacts": [
                {"filename": "table.sfdisk", "role": "partition-table", "format": "raw",
                 "compression": "none", "size_bytes": 1, "sha256": "b" * 64},
                {"filename": "p1.raw", "role": "partition-image", "format": "raw",
                 "compression": "none", "size_bytes": 1024, "sha256": "c" * 64,
                 "partition_id": "p1", "filesystem": "ext4"},
                {"filename": "range0.raw", "role": "boot-area", "format": "raw",
                 "compression": "none", "size_bytes": 512, "sha256": "d" * 64,
                 "source_offset_bytes": 0, "source_length_bytes": 512},
                {"filename": "range1.raw", "role": "boot-area", "format": "raw",
                 "compression": "none", "size_bytes": 2560, "sha256": "e" * 64,
                 "source_offset_bytes": 1536, "source_length_bytes": 2560},
            ],
        }
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        fake = FakeGuestFS()
        module = types.ModuleType("guestfs")
        module.GuestFS = lambda **kwargs: fake
        with patch.dict(sys.modules, {"guestfs": module}), patch(
            "feclora.storage.image_browser._prepare_partition_image",
            return_value=(self.image_path, "raw"),
        ) as prepare, patch(
            "feclora.storage.image_browser._CACHE_PARENT", self.repository / "cache",
        ):
            result = image_browser.browse_image(
                self.manifest_path, self.repository, 1, "/",
                expected_partition_count=1,
            )
        self.assertEqual(result["filesystem"], "ext4")
        self.assertEqual(result["partition"], "/dev/sda1")
        self.assertEqual(prepare.call_args.kwargs["artifact"].partition_id, "p1")
        self.assertEqual(prepare.call_args.kwargs["expected_size_bytes"], 1024)
        self.assertEqual(fake.mounted, ("/dev/sda1", "/"))

    def test_lists_directory_read_only_in_guestfs_appliance(self):
        result, guest = self._browse()
        self.assertEqual(result["filesystem"], "ext4")
        self.assertEqual([item["name"] for item in result["entries"]], ["docs", "hello.txt", "link"])
        self.assertEqual([item["kind"] for item in result["entries"]], ["directory", "file", "symlink"])
        self.assertEqual(guest.drive_options[1]["readonly"], 1)
        self.assertEqual(guest.mounted, ("/dev/sda1", "/"))
        self.assertTrue(guest.closed)

    def test_selects_verified_partition_device_instead_of_assuming_list_order(self):
        result, guest = self._browse(expected_partition_selector="/dev/sda1")
        self.assertEqual(result["partition"], "/dev/sda1")
        self.assertEqual(guest.mounted, ("/dev/sda1", "/"))

    def test_rejects_verified_partition_missing_from_guestfs_inventory(self):
        with self.assertRaisesRegex(image_browser.ImageBrowserError, "does not match"):
            self._browse(expected_partition_selector="/dev/sda2")

    def test_browser_session_is_reused_for_directory_navigation(self):
        first, _ = self._browse()
        second, _ = self._browse(path="/docs", session_id=first["session_id"])
        self.assertEqual(second["session_id"], first["session_id"])
        self.assertEqual(second["path"], "/docs")

    def test_downloads_only_regular_files_and_returns_bounded_content(self):
        result, _ = self._browse(path="/hello.txt", download=True)
        self.assertEqual(base64.b64decode(result["content_base64"]), b"hello")
        self.assertEqual(result["filename"], "hello.txt")

    def test_refuses_symlink_traversal(self):
        with self.assertRaisesRegex(image_browser.ImageBrowserError, "symbolic links"):
            self._browse(path="/link/secret")

    def test_rejects_parent_directory_traversal(self):
        with self.assertRaisesRegex(image_browser.ImageBrowserError, "normalized"):
            image_browser._guest_path("/docs/../etc")

    def test_reuses_cached_decoded_raw_image_without_redecoding(self):
        artifact = SimpleNamespace(
            role="disk-image", format="raw", compression="gzip",
            encryption="none", filename="disk.raw.gz", sha256="a" * 64,
        )
        manifest = SimpleNamespace(artifacts=[artifact], source_size_bytes=4096)
        source = self.repository / artifact.filename
        source.write_bytes(b"compressed")
        cache = self.repository / "session"
        cache.mkdir(mode=0o700)
        staged = cache / "disk.raw"
        payload = b"x" * 4096
        staged.write_bytes(payload)
        (cache / "disk.raw.sha256").write_text(hashlib.sha256(payload).hexdigest() + "\n")
        with patch("feclora.storage.disk_restore._verified_artifact_stream") as verified:
            path, image_format = image_browser._prepare_image(
                manifest, self.repository, cache, None,
            )
        verified.assert_not_called()
        self.assertEqual(path, staged)
        self.assertEqual(image_format, "raw")

    def test_redecodes_cached_raw_image_if_same_size_contents_are_corrupted(self):
        from contextlib import nullcontext

        artifact = SimpleNamespace(
            role="disk-image", format="raw", compression="gzip",
            encryption="none", filename="disk.raw.gz", sha256="a" * 64,
        )
        manifest = SimpleNamespace(artifacts=[artifact], source_size_bytes=4096)
        (self.repository / artifact.filename).write_bytes(b"compressed")
        cache = self.repository / "session"
        cache.mkdir(mode=0o700)
        staged = cache / "disk.raw"
        original = b"x" * 4096
        staged.write_bytes(original)
        (cache / "disk.raw.sha256").write_text(hashlib.sha256(original).hexdigest() + "\n")
        staged.write_bytes(b"z" * 4096)

        with patch(
            "feclora.storage.disk_restore._verified_artifact_stream",
            return_value=nullcontext(io.BytesIO(b"compressed")),
        ), patch(
            "feclora.storage.disk_restore._preflight_decoded_size",
        ), patch(
            "feclora.storage.disk_restore._decoded_stream",
            return_value=io.BytesIO(b"y" * 4096),
        ):
            path, image_format = image_browser._prepare_image(
                manifest, self.repository, cache, None,
            )

        self.assertEqual(path, staged)
        self.assertEqual(image_format, "raw")
        self.assertEqual(staged.read_bytes(), b"y" * 4096)
        self.assertEqual(
            (cache / "disk.raw.sha256").read_text(),
            hashlib.sha256(b"y" * 4096).hexdigest() + "\n",
        )

    def test_encrypted_qcow2_uses_distinct_staging_files_for_repeated_navigation(self):
        from contextlib import nullcontext

        artifact = SimpleNamespace(
            role="disk-image", format="qcow2", compression="none",
            encryption="age", filename="disk.qcow2.age", sha256="a" * 64,
        )
        manifest = SimpleNamespace(artifacts=[artifact], source_size_bytes=4096)
        (self.repository / artifact.filename).write_bytes(b"ciphertext")
        temporary = self.repository / "session"
        temporary.mkdir(mode=0o700)

        with patch(
            "feclora.storage.disk_restore._verified_artifact_stream",
            side_effect=lambda *args, **kwargs: nullcontext(io.BytesIO(b"decrypted qcow2")),
        ), patch("feclora.storage.image_browser._qcow2_header_is_self_contained"), patch(
            "feclora.storage.image_browser._qcow2_info",
        ):
            first, first_format = image_browser._prepare_image(
                manifest, self.repository, temporary, None,
            )
            second, second_format = image_browser._prepare_image(
                manifest, self.repository, temporary, None,
            )

        self.assertEqual((first_format, second_format), ("qcow2", "qcow2"))
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), b"decrypted qcow2")
        self.assertEqual(second.read_bytes(), b"decrypted qcow2")

    def test_encrypted_qcow2_staging_is_removed_when_validation_fails(self):
        from contextlib import nullcontext
        artifact = SimpleNamespace(
            role="disk-image", format="qcow2", compression="none",
            encryption="age", filename="disk.qcow2.age", sha256="a" * 64,
        )
        manifest = SimpleNamespace(artifacts=[artifact], source_size_bytes=4096)
        (self.repository / artifact.filename).write_bytes(b"ciphertext")
        temporary = self.repository / "failed-session"
        temporary.mkdir(mode=0o700)
        with patch(
            "feclora.storage.disk_restore._verified_artifact_stream",
            side_effect=lambda *args, **kwargs: nullcontext(io.BytesIO(b"decrypted qcow2")),
        ), patch(
            "feclora.storage.image_browser._qcow2_header_is_self_contained",
            side_effect=image_browser.ImageBrowserError("invalid QCOW2"),
        ):
            with self.assertRaisesRegex(image_browser.ImageBrowserError, "invalid QCOW2"):
                image_browser._prepare_image(manifest, self.repository, temporary, "secret")
        self.assertEqual(list(temporary.glob(".disk.qcow2.*")), [])

    def test_browse_removes_decrypted_partition_staging_after_guestfs_closes(self):
        artifact = {
            "filename": "partition.raw.age", "role": "partition-image",
            "format": "raw", "compression": "none", "encryption": "age",
            "size_bytes": 4096, "sha256": "a" * 64,
            "partition_id": "sda1", "filesystem": "ext4",
        }
        manifest = {
            "schema_version": 1, "image_id": "encrypted-partition",
            "image_type": "partition", "source_size_bytes": 4096,
            "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [artifact],
        }
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        (self.repository / artifact["filename"]).write_bytes(b"ciphertext")
        fake = FakeGuestFS()
        module = types.ModuleType("guestfs")
        module.GuestFS = lambda **kwargs: fake
        with patch.dict(sys.modules, {"guestfs": module}), patch(
            "feclora.storage.disk_restore._verified_artifact_stream",
            side_effect=lambda *args, **kwargs: __import__("contextlib").nullcontext(io.BytesIO(b"p" * 4096)),
        ), patch(
            "feclora.storage.image_browser._CACHE_PARENT", self.repository / "cache",
        ):
            result = image_browser.browse_image(
                self.manifest_path, self.repository, 0, "/", age_passphrase="symmetric secret",
            )
        session_directory = self.repository / "cache" / "image-browser" / result["session_id"]
        self.assertFalse((session_directory / "partition.raw").exists())
        self.assertTrue((session_directory / "session.json").exists())
        self.assertTrue(fake.closed)
    def test_qcow2_header_rejects_backing_file_before_qemu_inspection(self):
        header = bytearray(104)
        header[:4] = b"QFI\xfb"
        struct.pack_into(">I", header, 4, 3)
        struct.pack_into(">Q", header, 8, 104)
        struct.pack_into(">I", header, 16, 12)
        self.image_path.write_bytes(header)
        with self.assertRaisesRegex(image_browser.ImageBrowserError, "external backing"):
            image_browser._qcow2_header_is_self_contained(self.image_path)

    def test_qcow2_header_rejects_external_data_file_feature(self):
        header = bytearray(104)
        header[:4] = b"QFI\xfb"
        struct.pack_into(">I", header, 4, 3)
        struct.pack_into(">Q", header, 72, 0x4)
        self.image_path.write_bytes(header)
        with self.assertRaisesRegex(image_browser.ImageBrowserError, "external data files"):
            image_browser._qcow2_header_is_self_contained(self.image_path)

    def test_qcow2_external_dependencies_are_rejected(self):
        completed = types.SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "format": "qcow2", "virtual-size": 4096,
                "backing-filename": "/outside/base.qcow2",
            }),
        )
        with patch("feclora.storage.image_browser.shutil.which", return_value="/usr/bin/qemu-img"), patch(
            "feclora.storage.image_browser.subprocess.run", return_value=completed,
        ):
            with self.assertRaisesRegex(image_browser.ImageBrowserError, "external backing"):
                image_browser._qcow2_info(self.image_path, 4096)


    def test_prepares_qcow2_partition_as_verified_raw_for_browsing(self):
        manifest = image_browser.ImageManifest.from_dict({
            "schema_version": 1, "image_id": "partition-qcow2", "image_type": "partition",
            "source_size_bytes": 4096, "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [{
                "filename": "partition.qcow2", "role": "partition-image",
                "format": "qcow2", "compression": "none", "size_bytes": 100,
                "sha256": "a" * 64, "partition_id": "sda1", "filesystem": "ext4",
            }],
        })
        artifact = manifest.artifacts[0]
        (self.repository / artifact.filename).write_bytes(b"qcow2")
        temporary = self.repository / "private"
        temporary.mkdir()
        raw = temporary / "partition.raw"
        raw.write_bytes(b"x" * 4096)

        @contextmanager
        def verified_stream(*_args, **_kwargs):
            yield io.BytesIO(b"authenticated qcow2")

        with patch("feclora.storage.disk_restore._verified_artifact_stream", verified_stream), \
             patch("feclora.storage.partition_restore._qcow2_to_raw_temp", return_value=(str(raw), 4096)) as convert:
            prepared, image_format = image_browser._prepare_partition_image(
                manifest, self.repository, temporary, artifact=artifact,
            )
        self.assertEqual(prepared, raw)
        self.assertEqual(image_format, "raw")
        convert.assert_called_once()

    def test_browses_standalone_raw_partition_without_partition_table(self):
        manifest = {
            "schema_version": 1, "image_id": "partition-image",
            "image_type": "partition", "source_size_bytes": 4096,
            "logical_sector_size": 512, "partition_table": "none",
            "artifacts": [{
                "filename": "partition.raw", "role": "partition-image",
                "format": "raw", "compression": "none", "size_bytes": 4096,
                "sha256": "c" * 64, "partition_id": "sda1", "filesystem": "ext4",
            }],
        }
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        (self.repository / "partition.raw").write_bytes(b"x" * 4096)
        class PartitionGuestFS(FakeGuestFS):
            def list_partitions(self):
                return []
            def list_filesystems(self):
                return {"/dev/sda": "ext4"}
        fake = PartitionGuestFS()
        module = types.ModuleType("guestfs")
        module.GuestFS = lambda **kwargs: fake
        with patch.dict(sys.modules, {"guestfs": module}), patch(
            "feclora.storage.image_browser._CACHE_PARENT", self.repository / "cache"
        ), patch(
            "feclora.storage.image_browser._prepare_partition_image",
            return_value=(self.repository / "partition.raw", "raw"),
        ):
            result = image_browser.browse_image(self.manifest_path, self.repository, 0, "/")
        self.assertEqual(result["filesystem"], "ext4")
        self.assertEqual(result["partition"], "/dev/sda")
        self.assertEqual(fake.mounted, ("/dev/sda", "/"))
        self.assertEqual(fake.drive_options[1]["readonly"], 1)
        self.assertTrue(fake.closed)



if __name__ == "__main__":
    unittest.main()
