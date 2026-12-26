import io
import os
import tempfile
import unittest
from unittest.mock import patch

from feclora.storage.capture import (
    CaptureCancelled,
    CaptureError,
    build_capture_plan,
    capture_partition,
    capture_logical_volume,
    _read_partclone_status,
)


class FakeProcess:
    def __init__(self, argv, stdout_data=b"captured partition bytes", returncode=0):
        self.argv = argv
        self.stdout = io.BytesIO(stdout_data)
        self._returncode = returncode
        self.terminated = False

    def poll(self):
        return self._returncode if not self.terminated else -15

    def wait(self):
        return self._returncode if not self.terminated else -15

    def terminate(self):
        self.terminated = True


class CaptureTests(unittest.TestCase):
    def test_logical_volume_capture_requires_active_healthy_inventoried_lv(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = b"logical volume bytes"
            inventory = {
                "devices": [{
                    "path": "/dev/vg/root", "size_bytes": len(payload),
                    "major_minor": "253:4", "children": [],
                }],
                "volume_topology": {"status": "available", "volume_groups": [{
                    "status": "healthy", "logical_volumes": [{
                        "path": "/dev/mapper/vg-root", "size_bytes": len(payload),
                        "major_minor": "253:4", "hidden": False,
                        "snapshot": False, "health": None,
                    }],
                }]},
            }
            artifact = capture_logical_volume(
                "/dev/vg/root", None, directory, "root-lv.img", inventory,
                {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=lambda *_args, **_kwargs: FakeProcess(["dd"], payload),
            )
            self.assertEqual(artifact.role, "logical-volume-image")
            self.assertIsNone(artifact.partition_id)
            self.assertEqual(artifact.size_bytes, len(payload))

    def test_logical_volume_capture_rejects_conflicting_kernel_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            inventory = {
                "devices": [{
                    "path": "/dev/vg/root", "size_bytes": 32,
                    "major_minor": "253:4", "children": [],
                }],
                "volume_topology": {"status": "available", "volume_groups": [{
                    "status": "healthy", "logical_volumes": [{
                        "path": "/dev/vg/root", "size_bytes": 32,
                        "major_minor": "253:5", "hidden": False,
                        "snapshot": False, "health": None,
                    }],
                }]},
            }
            with self.assertRaisesRegex(CaptureError, "identities disagree"):
                capture_logical_volume(
                    "/dev/vg/root", None, directory, "conflict.img", inventory,
                    {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                    source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                )

    def test_logical_volume_capture_rejects_inactive_or_ambiguous_lv(self):
        with tempfile.TemporaryDirectory() as directory:
            base = {
                "devices": [{
                    "path": "/dev/vg/root", "size_bytes": 32,
                    "major_minor": "253:4", "children": [],
                }],
                "volume_topology": {"status": "available", "volume_groups": [{
                    "status": "healthy", "logical_volumes": [{
                        "path": "/dev/vg/root", "size_bytes": 32,
                        "major_minor": None, "hidden": False,
                        "snapshot": False, "health": None,
                    }],
                }]},
            }
            with self.assertRaisesRegex(CaptureError, "not active"):
                capture_logical_volume(
                    "/dev/vg/root", None, directory, "inactive.img", base,
                    {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                    source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                )
            base["volume_topology"]["volume_groups"].append({
                "status": "healthy", "logical_volumes": [{
                    "path": "/dev/vg/root", "size_bytes": 32,
                    "major_minor": "253:5", "hidden": False,
                    "snapshot": False, "health": None,
                }],
            })
            with self.assertRaisesRegex(CaptureError, "multiple logical volumes"):
                capture_logical_volume(
                    "/dev/vg/root", None, directory, "ambiguous.img", base,
                    {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                    source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                )

    def test_partclone_plan_uses_stdout_and_filesystem_aware_format(self):
        plan = build_capture_plan(
            "/dev/sda1", "ext4",
            {"partclone.ext4": "/usr/sbin/partclone.ext4", "dd": "/usr/bin/dd"},
        )
        self.assertEqual(plan.image_format, "partclone")
        self.assertEqual(
            plan.argv,
            ("/usr/sbin/partclone.ext4", "-c", "-s", "/dev/sda1", "-F", "-f", "1"),
        )

    def test_explicit_raw_format_bypasses_available_partclone(self):
        plan = build_capture_plan(
            "/dev/sda1", "ext4",
            {"partclone.ext4": "/usr/sbin/partclone.ext4", "dd": "/usr/bin/dd"},
            force_raw=True,
        )
        self.assertEqual(plan.image_format, "raw")
        self.assertEqual(plan.executable, "/usr/bin/dd")
        self.assertEqual(plan.argv, (
            "/usr/bin/dd", "if=/dev/sda1", "bs=4M", "status=none",
        ))

    def test_supported_filesystems_select_expected_partclone_tools(self):
        from feclora.storage.capture import _FILESYSTEM_TO_PARTCLONE
        expected = {
            "ext2": "partclone.extfs", "ext3": "partclone.extfs",
            "ext4": "partclone.ext4", "xfs": "partclone.xfs",
            "btrfs": "partclone.btrfs", "f2fs": "partclone.f2fs",
            "ntfs": "partclone.ntfs", "ntfs3": "partclone.ntfs",
            "fat": "partclone.fat", "fat12": "partclone.fat",
            "fat16": "partclone.fat", "fat32": "partclone.fat",
            "vfat": "partclone.fat", "exfat": "partclone.exfat",
        }
        for filesystem, executable in expected.items():
            with self.subTest(filesystem=filesystem):
                plan = build_capture_plan(
                    "/dev/sda1", filesystem,
                    {executable: "/usr/sbin/" + executable, "dd": "/usr/bin/dd"},
                )
                self.assertEqual(plan.image_format, "partclone")
                self.assertEqual(plan.executable, "/usr/sbin/" + executable)
                self.assertEqual(plan.filesystem, filesystem)
        self.assertTrue(set(expected).issubset(_FILESYSTEM_TO_PARTCLONE))

    def test_partclone_legacy_block_counters_map_to_partition_bytes(self):
        from feclora.storage.capture import _partclone_stderr_progress
        self.assertEqual(
            _partclone_stderr_progress(
                b"Current block: 25, Total block: 100, Complete: 25.00%", 8192,
            ),
            (2048, 8192),
        )
        self.assertIsNone(_partclone_stderr_progress(b"no progress yet", 8192))

    def test_capture_uses_partclone_legacy_stderr_block_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            progress = []
            proc = FakeProcess(["partclone.ext4"], b"partclone stream")
            def factory(argv, **kwargs):
                self.assertIn("-F", argv)
                self.assertIn("-f", argv)
                out_r, out_w = os.pipe()
                err_r, err_w = os.pipe()
                os.write(out_w, b"partclone stream")
                os.close(out_w)
                os.write(err_w, b"Current block: 25, Total block: 100, Complete: 25.00%\r")
                os.close(err_w)
                proc.stdout = os.fdopen(out_r, "rb")
                proc.stderr = os.fdopen(err_r, "rb")
                return proc
            with patch("feclora.storage.capture._partclone_supports_json_status", return_value=False):
                capture_partition(
                    "/dev/fake1", "ext4", directory, "part.img", "1",
                    {"partclone.ext4": "/usr/bin/partclone.ext4"},
                    device_validator=lambda _path: True,
                    source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                    expected_size_bytes=8192,
                    progress_callback=lambda done, total: progress.append((done, total)),
                    popen_factory=factory,
                )
            self.assertIn((2048, 8192), progress)
            self.assertEqual(os.listdir(directory), ["part.img"])

    def test_partclone_json_status_is_parsed_as_logical_data_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "status.json")
            with open(path, "w", encoding="utf-8") as stream:
                stream.write(
                    '{"schema_version":1,"partclone":{"block_size":4096,'
                    '"progress":{"copied_blocks":12,"total_block":30}}}'
                )
            self.assertEqual(_read_partclone_status(path), (49152, 122880))

    def test_partclone_json_status_rejects_unsafe_or_invalid_documents(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "status.json")
            with open(path, "w", encoding="utf-8") as stream:
                stream.write('{"schema_version":1,"partclone":{"progress":{}}}')
            self.assertIsNone(_read_partclone_status(path))
            os.unlink(path)
            os.symlink("/etc/passwd", path)
            self.assertIsNone(_read_partclone_status(path))

    @patch("feclora.storage.capture._partclone_supports_json_status", return_value=True)
    def test_capture_uses_native_partclone_status_when_supported(self, supports_json):
        with tempfile.TemporaryDirectory() as directory:
            progress = []
            payload = b"partclone stream"
            def factory(argv, **kwargs):
                status_arg = next(arg for arg in argv if arg.startswith("--json-status="))
                status_path = status_arg.split("=", 1)[1]
                with open(status_path, "w", encoding="utf-8") as stream:
                    stream.write(
                        '{"schema_version":1,"partclone":{"block_size":1024,'
                        '"progress":{"copied_blocks":2,"total_block":4}}}'
                    )
                self.assertIn("--json-fresh=1", argv)
                return FakeProcess(argv, payload)
            artifact = capture_partition(
                "/dev/fake1", "ext4", directory, "part.img", "1",
                {"partclone.ext4": "/usr/bin/partclone.ext4"},
                device_validator=lambda _path: True,
                source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                progress_callback=lambda done, total: progress.append((done, total)),
                popen_factory=factory,
            )
            self.assertEqual(progress, [(2048, 4096)])
            self.assertEqual(artifact.format, "partclone")
            self.assertEqual(os.listdir(directory), ["part.img"])

    def test_unknown_filesystem_uses_raw_dd(self):
        plan = build_capture_plan("/dev/sda1", "unknown", {"dd": "/usr/bin/dd"})
        self.assertEqual(plan.image_format, "raw")
        self.assertEqual(
            plan.argv,
            ("/usr/bin/dd", "if=/dev/sda1", "bs=4M", "status=none"),
        )

    def test_no_supported_tool_fails_closed(self):
        with self.assertRaises(CaptureError):
            build_capture_plan("/dev/sda1", "mystery", {"dd": None})

    def test_rejects_non_device_source(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(CaptureError, "block device"):
                capture_partition(
                    "/dev/not-a-device", "ext4", directory, "part.img",
                    "1", {"partclone.extfs": "/usr/bin/partclone.extfs"},
                )

    def test_successful_capture_publishes_only_after_process_success(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = FakeProcess(["/usr/bin/dd"])
            def factory(argv, **kwargs):
                self.assertEqual(argv[0], "/usr/bin/dd")
                return proc
            artifact = capture_partition(
                "/dev/fake1", "unknown", directory, "part.raw", "1",
                {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=factory,
            )
            with open(os.path.join(directory, "part.raw"), "rb") as stream:
                self.assertEqual(stream.read(), b"captured partition bytes")
            self.assertEqual(artifact.format, "raw")
            self.assertEqual(
                sorted(os.listdir(directory)), ["part.raw"]
            )

    def test_progress_callback_receives_byte_count_and_raw_total(self):
        with tempfile.TemporaryDirectory() as directory:
            progress = []
            payload = b"captured partition bytes"
            artifact = capture_partition(
                "/dev/fake1", None, directory, "part.raw", "1",
                {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                expected_size_bytes=len(payload),
                progress_callback=lambda done, total: progress.append((done, total)),
                popen_factory=lambda *_args, **_kwargs: FakeProcess(["dd"], payload),
            )
            self.assertEqual(progress[-1], (len(payload), len(payload)))
            self.assertEqual(artifact.format, "raw")
    def test_cancelling_partition_capture_never_publishes_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = FakeProcess(["dd"], b"partial payload", returncode=None)
            def cancel(_done, _total):
                raise CaptureCancelled("operator cancelled")
            with self.assertRaisesRegex(CaptureCancelled, "cancelled"):
                capture_partition(
                    "/dev/fake1", None, directory, "part.raw", "1",
                    {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                    source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                    progress_callback=cancel,
                    popen_factory=lambda *_args, **_kwargs: proc,
                )
            self.assertEqual(os.listdir(directory), [])
            self.assertTrue(proc.terminated)
    def test_explicit_dd_read_failure_is_classified_and_not_published(self):
        with tempfile.TemporaryDirectory() as directory:
            def factory(_argv, **kwargs):
                kwargs["stderr"].write(b"dd: error reading '/dev/fake1': Input/output error\\n")
                return FakeProcess(["dd"], returncode=1)
            with self.assertRaises(CaptureError) as raised:
                capture_partition(
                    "/dev/fake1", None, directory, "read-failed.raw", "1",
                    {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                    source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                    popen_factory=factory,
                )
            self.assertEqual(raised.exception.diagnostic_category, "read_error")
            self.assertEqual(os.listdir(directory), [])

    def test_partclone_read_failure_after_progress_output_is_classified_and_not_published(self):
        with tempfile.TemporaryDirectory() as directory:
            def factory(argv, **kwargs):
                stdout_read, stdout_write = os.pipe()
                os.write(stdout_write, b"partial Partclone stream")
                os.close(stdout_write)
                stderr_stream = tempfile.TemporaryFile(mode="w+b")
                stderr_stream.write(b"progress update\\n" * 700)
                stderr_stream.write(b"Partclone: error reading device: Input/output error\\n")
                stderr_stream.seek(0)
                process = FakeProcess(argv, returncode=1)
                process.stdout = os.fdopen(stdout_read, "rb")
                process.stderr = stderr_stream
                return process

            with patch("feclora.storage.capture._partclone_supports_json_status", return_value=False):
                with self.assertRaises(CaptureError) as raised:
                    capture_partition(
                        "/dev/fake1", "ext4", directory, "partclone-read-failed.img", "1",
                        {"partclone.ext4": "/usr/bin/partclone.ext4"},
                        device_validator=lambda _path: True,
                        source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                        popen_factory=factory,
                    )

            self.assertEqual(raised.exception.diagnostic_category, "read_error")
            self.assertEqual(os.listdir(directory), [])

    def test_ambiguous_io_error_is_not_misclassified_as_read_failure(self):
        from feclora.storage.process_diagnostics import process_diagnostic_category
        self.assertIsNone(process_diagnostic_category("dd: write error: Input/output error"))
        self.assertIsNone(process_diagnostic_category("Input/output error"))

    def test_failed_producer_does_not_publish_partial_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = FakeProcess(["/usr/bin/dd"], returncode=1)
            with self.assertRaisesRegex(CaptureError, "status 1"):
                capture_partition(
                    "/dev/fake1", None, directory, "part.raw", "1",
                    {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                    source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                    popen_factory=lambda *_args, **_kwargs: proc,
                )
            self.assertEqual(os.listdir(directory), [])

    def test_refuses_existing_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "part.raw")
            with open(path, "wb") as stream:
                stream.write(b"keep")
            proc = FakeProcess(["/usr/bin/dd"])
            with self.assertRaisesRegex(CaptureError, "already exists"):
                capture_partition(
                    "/dev/fake1", None, directory, "part.raw", "1",
                    {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                    source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                    popen_factory=lambda *_args, **_kwargs: proc,
                )
            with open(path, "rb") as stream:
                self.assertEqual(stream.read(), b"keep")

    def test_failed_repository_directory_sync_rolls_back_own_published_inode(self):
        with tempfile.TemporaryDirectory() as directory:
            real_fsync = os.fsync
            repository_info = os.stat(directory)

            def fail_directory_sync(fd):
                info = os.fstat(fd)
                if (info.st_dev, info.st_ino) == (repository_info.st_dev, repository_info.st_ino):
                    raise OSError("simulated repository directory sync failure")
                return real_fsync(fd)

            with patch("feclora.storage.capture.os.fsync", side_effect=fail_directory_sync):
                with self.assertRaisesRegex(CaptureError, "capture failed"):
                    capture_partition(
                        "/dev/fake1", None, directory, "part.raw", "1",
                        {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                        source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                        popen_factory=lambda *_args, **_kwargs: FakeProcess(["dd"]),
                    )

            self.assertEqual(os.listdir(directory), [])

    def test_capture_rollback_preserves_replacement_at_final_name(self):
        with tempfile.TemporaryDirectory() as directory:
            final_path = os.path.join(directory, "part.raw")
            real_fsync = os.fsync
            repository_info = os.stat(directory)
            replaced = False

            def replace_then_fail_directory_sync(fd):
                nonlocal replaced
                info = os.fstat(fd)
                if ((info.st_dev, info.st_ino) == (repository_info.st_dev, repository_info.st_ino)
                        and not replaced):
                    replaced = True
                    os.unlink(final_path)
                    with open(final_path, "wb") as stream:
                        stream.write(b"concurrent replacement")
                    raise OSError("simulated directory sync failure")
                return real_fsync(fd)

            with patch("feclora.storage.capture.os.fsync", side_effect=replace_then_fail_directory_sync):
                with self.assertRaisesRegex(CaptureError, "capture failed"):
                    capture_partition(
                        "/dev/fake1", None, directory, "part.raw", "1",
                        {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                        source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                        popen_factory=lambda *_args, **_kwargs: FakeProcess(["dd"]),
                    )

            with open(final_path, "rb") as stream:
                self.assertEqual(stream.read(), b"concurrent replacement")
            self.assertEqual(os.listdir(directory), ["part.raw"])

    def test_rejects_repository_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            link = directory + "-link"
            os.symlink(directory, link)
            self.addCleanup(os.unlink, link)
            with self.assertRaisesRegex(CaptureError, "not a symlink"):
                capture_partition(
                    "/dev/fake1", None, link, "part.raw", "1",
                    {"dd": "/usr/bin/dd"}, device_validator=lambda _path: True,
                    source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                    popen_factory=lambda *_args, **_kwargs: FakeProcess(["dd"]),
                )


if __name__ == "__main__":
    unittest.main()
