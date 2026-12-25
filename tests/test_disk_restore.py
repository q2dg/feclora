import gzip
import hashlib
import io
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from feclora.storage.disk_restore import DiskRestoreCancelled, DiskRestoreError, restore_disk, _verified_artifact_stream
from unittest.mock import patch


class RecordingInput:
    def __init__(self):
        import io
        self.buffer = io.BytesIO()
    def write(self, data):
        return self.buffer.write(data)
    def close(self):
        pass
    def getvalue(self):
        return self.buffer.getvalue()

class FakeProcess:
    def __init__(self, readback=b""):
        self.stdin = RecordingInput()
        self.stdout = io.BytesIO(readback)
        self.returncode = 0
        self.terminated = False
    def poll(self):
        return -15 if self.terminated else self.returncode
    def wait(self):
        return self.poll()
    def terminate(self):
        self.terminated = True


class DiskRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.payload = b"fake disk bytes" * 64
        self.stored = gzip.compress(self.payload, mtime=0)
        with open(os.path.join(self.temp.name, "disk.raw.gz"), "wb") as stream:
            stream.write(self.stored)
        manifest = {
            "schema_version": 1, "image_id": "test-image", "image_type": "disk",
            "source_size_bytes": len(self.payload), "logical_sector_size": 512,
            "partition_table": "gpt",
            "artifacts": [
                {"filename": "disk.raw.gz", "role": "disk-image", "format": "raw",
                 "compression": "gzip", "size_bytes": len(self.stored),
                 "sha256": hashlib.sha256(self.stored).hexdigest()},
                {"filename": "table.sfdisk", "role": "partition-table", "format": "raw",
                 "compression": "none", "size_bytes": 1, "sha256": "a" * 64},
            ],
        }
        self.manifest = os.path.join(self.temp.name, "image.manifest.json")
        with open(self.manifest, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream)
        self.executables = {"dd": "/usr/bin/dd", "lsblk": "/usr/bin/lsblk"}
        self.started = []
    def runner(self, command, **kwargs):
        return SimpleNamespace(stdout=f"{len(self.payload)} disk 512 0\n")
    def restore(self, **kwargs):
        return restore_disk(
            self.manifest, self.temp.name, "/dev/fake",
            confirmation="ERASE /dev/fake", executables=self.executables,
            device_validator=lambda _path: True, runner=self.runner,
            target_safety_check=lambda _path: None, effective_uid=lambda: 0,
            popen_factory=lambda *args, **kw: self.started.append((args, kw)) or FakeProcess(self.payload),
            **kwargs,
        )
    def test_requires_exact_destructive_confirmation(self):
        with self.assertRaisesRegex(DiskRestoreError, "confirmation"):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake", confirmation="yes",
                executables=self.executables, device_validator=lambda _path: True,
                runner=self.runner, target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=lambda *a, **k: self.fail("dd must not start"),
            )
    def test_validates_digest_before_starting_dd(self):
        with open(os.path.join(self.temp.name, "disk.raw.gz"), "ab") as stream:
            stream.write(b"tamper")
        with self.assertRaisesRegex(DiskRestoreError, "size|SHA-256"):
            self.restore()
        self.assertEqual(self.started, [])
    def test_larger_gpt_target_relocates_and_verifies_backup_header(self):
        commands = []
        def large_runner(command, **kwargs):
            commands.append(command)
            if command[0] == "/usr/bin/lsblk":
                return SimpleNamespace(stdout=f"{len(self.payload) + 1024 * 1024} disk 512 0\n")
            return SimpleNamespace(stdout="")
        processes = []
        def factory(*args, **kwargs):
            process = FakeProcess(self.payload)
            processes.append(process)
            return process
        result = restore_disk(
            self.manifest, self.temp.name, "/dev/fake",
            confirmation="ERASE /dev/fake",
            executables={**self.executables, "sgdisk": "/usr/bin/sgdisk"},
            device_validator=lambda _path: True, runner=large_runner,
            target_safety_check=lambda _path: None, effective_uid=lambda: 0,
            popen_factory=factory,
        )
        self.assertEqual(result.image_id, "test-image")
        self.assertEqual(commands[1][-2:], ["-e", "/dev/fake"])
        self.assertEqual(commands[2][-2:], ["-v", "/dev/fake"])
        self.assertEqual(len(processes), 2)

    def test_rejects_small_target_before_starting_dd(self):
        def small_runner(command, **kwargs):
            return SimpleNamespace(stdout="10 disk 512 0\n")
        with self.assertRaisesRegex(DiskRestoreError, "smaller"):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake", executables=self.executables,
                device_validator=lambda _path: True, runner=small_runner,
                target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=lambda *a, **k: self.fail("dd must not start"),
            )
    def test_age_encrypted_restore_requires_identity_before_dd(self):
        with open(self.manifest, encoding="utf-8") as stream:
            manifest = json.load(stream)
        manifest["artifacts"][0]["encryption"] = "age"
        with open(self.manifest, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream)
        with self.assertRaisesRegex(DiskRestoreError, "identity file or symmetric passphrase is required"):
            self.restore()
        self.assertEqual(self.started, [])

    def test_wrong_age_passphrase_fails_before_authorization_or_dd(self):
        from feclora.storage.image_security import ImageSecurityError

        with open(self.manifest, encoding="utf-8") as stream:
            manifest = json.load(stream)
        manifest["artifacts"][0]["encryption"] = "age"
        with open(self.manifest, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream)

        authorization = []
        with patch(
            "feclora.storage.disk_restore.decrypt_artifact_stream_with_passphrase_to_temp",
            side_effect=ImageSecurityError("incorrect passphrase"),
        ):
            with self.assertRaisesRegex(DiskRestoreError, "decryption/authentication failed"):
                self.restore(
                    age_passphrase="wrong passphrase",
                    pre_write_callback=lambda: authorization.append("authorized"),
                )

        self.assertEqual(authorization, [])
        self.assertEqual(self.started, [])

    def test_pre_write_callback_runs_after_successful_preflight(self):
        calls = []
        self.restore(pre_write_callback=lambda: calls.append("authorized"))
        self.assertEqual(calls, ["authorized"])
        self.assertEqual(len(self.started), 2)

    def test_pre_write_callback_does_not_run_when_artifact_preflight_fails(self):
        with open(os.path.join(self.temp.name, "disk.raw.gz"), "ab") as stream:
            stream.write(b"tamper")
        calls = []
        with self.assertRaises(DiskRestoreError):
            self.restore(pre_write_callback=lambda: calls.append("authorized"))
        self.assertEqual(calls, [])
        self.assertEqual(self.started, [])

    def test_streams_verified_decompressed_bytes_to_dd(self):
        proc = FakeProcess(self.payload)
        result = restore_disk(
            self.manifest, self.temp.name, "/dev/fake",
            confirmation="ERASE /dev/fake", executables=self.executables,
            device_validator=lambda _path: True, runner=self.runner,
            target_safety_check=lambda _path: None, effective_uid=lambda: 0,
            popen_factory=lambda *args, **kwargs: proc,
        )
        self.assertEqual(result.image_id, "test-image")
        self.assertEqual(proc.stdin.getvalue(), self.payload)
    def test_reports_restore_write_progress(self):
        progress = []
        proc = FakeProcess(self.payload)
        result = restore_disk(
            self.manifest, self.temp.name, "/dev/fake",
            confirmation="ERASE /dev/fake", executables=self.executables,
            device_validator=lambda _path: True, runner=self.runner,
            target_safety_check=lambda _path: None, effective_uid=lambda: 0,
            popen_factory=lambda *a, **k: proc,
            progress_callback=lambda done, total: progress.append((done, total)),
        )
        self.assertEqual(result.image_id, "test-image")
        self.assertEqual(progress[-1], (len(self.payload), len(self.payload)))
    def test_cancellation_stops_dd_and_reports_partial_target(self):
        class RunningProcess(FakeProcess):
            def poll(self):
                return -15 if self.terminated else None
        proc = RunningProcess()
        with self.assertRaisesRegex(DiskRestoreCancelled, "cancel"):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake", executables=self.executables,
                device_validator=lambda _path: True, runner=self.runner,
                target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=lambda *a, **k: proc,
                progress_callback=lambda *_args: (_ for _ in ()).throw(DiskRestoreCancelled("operator cancel")),
            )
        self.assertTrue(proc.terminated)
    def test_rejects_destination_readback_mismatch(self):
        processes = []
        def factory(*args, **kwargs):
            proc = FakeProcess(self.payload if not processes else b"corrupted target")
            processes.append(proc)
            return proc
        with self.assertRaisesRegex(DiskRestoreError, "read-back verification failed"):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake", executables=self.executables,
                device_validator=lambda _path: True, runner=self.runner,
                target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=factory,
            )
        self.assertEqual(len(processes), 2)
    def test_rechecks_target_safety_before_dd(self):
        calls = []
        def safety(_path):
            calls.append(True)
            if len(calls) == 2:
                from feclora.storage.source_safety import SourceSafetyError
                raise SourceSafetyError("mounted")
        with self.assertRaisesRegex(DiskRestoreError, "became unsafe"):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake", executables=self.executables,
                device_validator=lambda _path: True, runner=self.runner,
                target_safety_check=safety, effective_uid=lambda: 0,
                popen_factory=lambda *a, **k: self.fail("dd must not start"),
            )


    def test_age_decryption_stages_on_local_temp_not_read_only_repository(self):
        import hashlib
        with tempfile.TemporaryDirectory() as repository, tempfile.TemporaryDirectory() as local_stage:
            encrypted = b"ciphertext"
            artifact_path = os.path.join(repository, "disk.raw.age")
            with open(artifact_path, "wb") as stream:
                stream.write(encrypted)
            identity = os.path.join(repository, "identity.txt")
            with open(identity, "w", encoding="ascii") as stream:
                stream.write("AGE-SECRET-KEY-1TEST\n")
            artifact = SimpleNamespace(
                filename="disk.raw.age", size_bytes=len(encrypted),
                sha256=hashlib.sha256(encrypted).hexdigest(), encryption="age",
            )
            observed = {}

            def fake_decrypt(_stream, _identity, directory, **_kwargs):
                observed["directory"] = directory
                path = os.path.join(directory, "decrypted")
                with open(path, "wb") as output:
                    output.write(b"decrypted compressed bytes")
                return path

            with patch("feclora.storage.disk_restore.tempfile.gettempdir", return_value=local_stage), patch(
                "feclora.storage.disk_restore.decrypt_artifact_stream_to_temp", side_effect=fake_decrypt
            ):
                with _verified_artifact_stream(repository, artifact, identity, "age") as plaintext:
                    self.assertEqual(plaintext.read(), b"decrypted compressed bytes")
            self.assertEqual(observed["directory"], local_stage)
            self.assertEqual(os.listdir(local_stage), [])


    def _write_raw_partition_bundle_fixture(self):
        pieces = {
            "table.sfdisk": b"label: dos\\n",
            "before.raw": b"B" * 512,
            "partition.raw": b"P" * 1024,
            "after.raw": b"A" * 2560,
        }
        for filename, payload in pieces.items():
            with open(os.path.join(self.temp.name, filename), "wb") as stream:
                stream.write(payload)
        manifest = {
            "schema_version": 1, "image_id": "bundle-image", "image_type": "disk",
            "source_size_bytes": 4096, "logical_sector_size": 512,
            "partition_table": "mbr",
            "partitions": [{"number": 1, "start_lba": 1, "size_lba": 2, "type": "83"}],
            "artifacts": [
                {"filename": "table.sfdisk", "role": "partition-table", "format": "raw",
                 "compression": "none", "size_bytes": len(pieces["table.sfdisk"]),
                 "sha256": hashlib.sha256(pieces["table.sfdisk"]).hexdigest()},
                {"filename": "before.raw", "role": "boot-area", "format": "raw",
                 "compression": "none", "size_bytes": 512,
                 "sha256": hashlib.sha256(pieces["before.raw"]).hexdigest(),
                 "source_offset_bytes": 0, "source_length_bytes": 512},
                {"filename": "partition.raw", "role": "partition-image", "format": "raw",
                 "compression": "none", "size_bytes": 1024,
                 "sha256": hashlib.sha256(pieces["partition.raw"]).hexdigest(),
                 "partition_id": "p1"},
                {"filename": "after.raw", "role": "boot-area", "format": "raw",
                 "compression": "none", "size_bytes": 2560,
                 "sha256": hashlib.sha256(pieces["after.raw"]).hexdigest(),
                 "source_offset_bytes": 1536, "source_length_bytes": 2560},
            ],
        }
        with open(self.manifest, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream)
        expected = pieces["before.raw"] + pieces["partition.raw"] + pieces["after.raw"]
        return expected

    def test_restores_raw_partition_bundle_through_verified_disk_materialization(self):
        expected = self._write_raw_partition_bundle_fixture()
        processes = []

        def factory(*args, **kwargs):
            proc = FakeProcess(expected)
            processes.append(proc)
            return proc

        result = restore_disk(
            self.manifest, self.temp.name, "/dev/fake",
            confirmation="ERASE /dev/fake", executables=self.executables,
            device_validator=lambda _path: True,
            runner=lambda _command, **_kwargs: SimpleNamespace(stdout="4096 disk 512 0\\n"),
            target_safety_check=lambda _path: None, effective_uid=lambda: 0,
            popen_factory=factory,
        )
        self.assertEqual(result.image_id, "bundle-image")
        self.assertEqual(processes[0].stdin.getvalue(), expected)
        self.assertEqual(len(processes), 2)

    def test_restores_partclone_bundle_with_mocked_restore_raw_file_output(self):
        pieces = {
            "table.sfdisk": b"label: dos\\n",
            "before.raw": b"B" * 512,
            "partition.partclone": b"mock-partclone-image",
            "after.raw": b"A" * 2560,
        }
        for filename, payload in pieces.items():
            with open(os.path.join(self.temp.name, filename), "wb") as stream:
                stream.write(payload)
        manifest = {
            "schema_version": 1, "image_id": "partclone-bundle", "image_type": "disk",
            "source_size_bytes": 4096, "logical_sector_size": 512,
            "partition_table": "mbr",
            "partitions": [{
                "number": 1, "start_lba": 1, "size_lba": 2, "type": "83",
                "filesystem": "ext4",
            }],
            "artifacts": [
                {"filename": "table.sfdisk", "role": "partition-table", "format": "raw",
                 "compression": "none", "size_bytes": len(pieces["table.sfdisk"]),
                 "sha256": hashlib.sha256(pieces["table.sfdisk"]).hexdigest()},
                {"filename": "before.raw", "role": "boot-area", "format": "raw",
                 "compression": "none", "size_bytes": 512,
                 "sha256": hashlib.sha256(pieces["before.raw"]).hexdigest(),
                 "source_offset_bytes": 0, "source_length_bytes": 512},
                {"filename": "partition.partclone", "role": "partition-image", "format": "partclone",
                 "filesystem": "ext4", "partition_id": "p1", "compression": "none",
                 "size_bytes": len(pieces["partition.partclone"]),
                 "sha256": hashlib.sha256(pieces["partition.partclone"]).hexdigest()},
                {"filename": "after.raw", "role": "boot-area", "format": "raw",
                 "compression": "none", "size_bytes": 2560,
                 "sha256": hashlib.sha256(pieces["after.raw"]).hexdigest(),
                 "source_offset_bytes": 1536, "source_length_bytes": 2560},
            ],
        }
        with open(self.manifest, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream)

        restored_partition = b"P" * 1024
        expected = pieces["before.raw"] + restored_partition + pieces["after.raw"]
        commands = []

        def factory(command, **kwargs):
            commands.append(command)
            if command[0] == "/usr/bin/partclone.ext4":
                output_path = command[command.index("-o") + 1]
                with open(output_path, "xb") as output:
                    output.write(restored_partition)
                return FakeProcess()
            return FakeProcess(expected)

        result = restore_disk(
            self.manifest, self.temp.name, "/dev/fake",
            confirmation="ERASE /dev/fake",
            executables={**self.executables, "partclone.ext4": "/usr/bin/partclone.ext4"},
            device_validator=lambda _path: True,
            runner=lambda _command, **_kwargs: SimpleNamespace(stdout="4096 disk 512 0\\n"),
            target_safety_check=lambda _path: None, effective_uid=lambda: 0,
            popen_factory=factory,
        )

        self.assertEqual(result.image_id, "partclone-bundle")
        self.assertEqual(commands[0][0], "/usr/bin/partclone.ext4")
        self.assertIn("--restore_raw_file", commands[0])
        self.assertEqual(commands[0][commands[0].index("-o") + 1].endswith("p1.raw"), True)
        self.assertEqual(commands[1][0], "/usr/bin/dd")
        self.assertEqual(commands[2][0], "/usr/bin/dd")

    def test_partclone_output_size_mismatch_prevents_target_write(self):
        pieces = {
            "table.sfdisk": b"label: dos\\n",
            "before.raw": b"B" * 512,
            "partition.partclone": b"mock-partclone-image",
            "after.raw": b"A" * 2560,
        }
        for filename, payload in pieces.items():
            with open(os.path.join(self.temp.name, filename), "wb") as stream:
                stream.write(payload)
        manifest = {
            "schema_version": 1, "image_id": "partclone-bundle", "image_type": "disk",
            "source_size_bytes": 4096, "logical_sector_size": 512, "partition_table": "mbr",
            "partitions": [{"number": 1, "start_lba": 1, "size_lba": 2, "type": "83", "filesystem": "ext4"}],
            "artifacts": [
                {"filename": "table.sfdisk", "role": "partition-table", "format": "raw",
                 "compression": "none", "size_bytes": len(pieces["table.sfdisk"]),
                 "sha256": hashlib.sha256(pieces["table.sfdisk"]).hexdigest()},
                {"filename": "before.raw", "role": "boot-area", "format": "raw",
                 "compression": "none", "size_bytes": 512, "sha256": hashlib.sha256(pieces["before.raw"]).hexdigest(),
                 "source_offset_bytes": 0, "source_length_bytes": 512},
                {"filename": "partition.partclone", "role": "partition-image", "format": "partclone",
                 "filesystem": "ext4", "partition_id": "p1", "compression": "none",
                 "size_bytes": len(pieces["partition.partclone"]),
                 "sha256": hashlib.sha256(pieces["partition.partclone"]).hexdigest()},
                {"filename": "after.raw", "role": "boot-area", "format": "raw",
                 "compression": "none", "size_bytes": 2560, "sha256": hashlib.sha256(pieces["after.raw"]).hexdigest(),
                 "source_offset_bytes": 1536, "source_length_bytes": 2560},
            ],
        }
        with open(self.manifest, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream)

        commands = []
        def factory(command, **kwargs):
            commands.append(command)
            if command[0] == "/usr/bin/partclone.ext4":
                output_path = command[command.index("-o") + 1]
                with open(output_path, "xb") as output:
                    output.write(b"P" * 1023)
                return FakeProcess()
            self.fail("dd must not start when Partclone output geometry is wrong")

        with self.assertRaisesRegex(DiskRestoreError, "does not match partition geometry"):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake",
                executables={**self.executables, "partclone.ext4": "/usr/bin/partclone.ext4"},
                device_validator=lambda _path: True,
                runner=lambda _command, **_kwargs: SimpleNamespace(stdout="4096 disk 512 0\\n"),
                target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=factory,
            )
        self.assertEqual(len(commands), 1)
        self.assertIn("--restore_raw_file", commands[0])

        missing_output_commands = []
        def missing_output_factory(command, **kwargs):
            missing_output_commands.append(command)
            if command[0] == "/usr/bin/partclone.ext4":
                return FakeProcess()
            self.fail("dd must not start when Partclone creates no output")

        with self.assertRaisesRegex(DiskRestoreError, "did not create"):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake",
                executables={**self.executables, "partclone.ext4": "/usr/bin/partclone.ext4"},
                device_validator=lambda _path: True,
                runner=lambda _command, **_kwargs: SimpleNamespace(stdout="4096 disk 512 0\\n"),
                target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=missing_output_factory,
            )
        self.assertEqual(len(missing_output_commands), 1)
        self.assertIn("--restore_raw_file", missing_output_commands[0])

        failed_commands = []
        def failed_factory(command, **kwargs):
            failed_commands.append(command)
            process = FakeProcess()
            process.returncode = 9
            return process

        with self.assertRaises(DiskRestoreError):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake",
                executables={**self.executables, "partclone.ext4": "/usr/bin/partclone.ext4"},
                device_validator=lambda _path: True,
                runner=lambda _command, **_kwargs: SimpleNamespace(stdout="4096 disk 512 0\\n"),
                target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=failed_factory,
            )
        self.assertEqual(len(failed_commands), 1)

        symlink_commands = []
        def symlink_factory(command, **kwargs):
            symlink_commands.append(command)
            if command[0] == "/usr/bin/partclone.ext4":
                output_path = command[command.index("-o") + 1]
                os.symlink(os.path.join(self.temp.name, "table.sfdisk"), output_path)
                return FakeProcess()
            self.fail("dd must not start when Partclone output is a symlink")

        with self.assertRaisesRegex(DiskRestoreError, "safely accessible"):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake",
                executables={**self.executables, "partclone.ext4": "/usr/bin/partclone.ext4"},
                device_validator=lambda _path: True,
                runner=lambda _command, **_kwargs: SimpleNamespace(stdout="4096 disk 512 0\\n"),
                target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=symlink_factory,
            )
        self.assertEqual(len(symlink_commands), 1)

    def test_partclone_bundle_decompression_failure_prevents_execution_and_target_write(self):
        pieces = {
            "table.sfdisk": b"label: dos\\n",
            "before.raw": b"B" * 512,
            "partition.partclone": b"not-a-gzip-stream",
            "after.raw": b"A" * 2560,
        }
        for filename, payload in pieces.items():
            with open(os.path.join(self.temp.name, filename), "wb") as stream:
                stream.write(payload)
        manifest = {
            "schema_version": 1, "image_id": "partclone-bundle", "image_type": "disk",
            "source_size_bytes": 4096, "logical_sector_size": 512, "partition_table": "mbr",
            "partitions": [{"number": 1, "start_lba": 1, "size_lba": 2, "type": "83", "filesystem": "ext4"}],
            "artifacts": [
                {"filename": "table.sfdisk", "role": "partition-table", "format": "raw",
                 "compression": "none", "size_bytes": len(pieces["table.sfdisk"]),
                 "sha256": hashlib.sha256(pieces["table.sfdisk"]).hexdigest()},
                {"filename": "before.raw", "role": "boot-area", "format": "raw",
                 "compression": "none", "size_bytes": 512,
                 "sha256": hashlib.sha256(pieces["before.raw"]).hexdigest(),
                 "source_offset_bytes": 0, "source_length_bytes": 512},
                {"filename": "partition.partclone", "role": "partition-image", "format": "partclone",
                 "filesystem": "ext4", "partition_id": "p1", "compression": "gzip",
                 "size_bytes": len(pieces["partition.partclone"]),
                 "sha256": hashlib.sha256(pieces["partition.partclone"]).hexdigest()},
                {"filename": "after.raw", "role": "boot-area", "format": "raw",
                 "compression": "none", "size_bytes": 2560,
                 "sha256": hashlib.sha256(pieces["after.raw"]).hexdigest(),
                 "source_offset_bytes": 1536, "source_length_bytes": 2560},
            ],
        }
        with open(self.manifest, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream)

        started = []
        authorization = []
        with self.assertRaisesRegex(DiskRestoreError, "Partclone artifact p1 decompression failed"):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake",
                executables={**self.executables, "partclone.ext4": "/usr/bin/partclone.ext4"},
                device_validator=lambda _path: True,
                runner=lambda _command, **_kwargs: SimpleNamespace(stdout="4096 disk 512 0\\n"),
                target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=lambda *args, **kwargs: started.append(args),
                pre_write_callback=lambda: authorization.append("authorized"),
            )
        self.assertEqual(started, [])
        self.assertEqual(authorization, [])

    def test_bundle_decompression_failure_prevents_target_authorization_and_write(self):
        self._write_raw_partition_bundle_fixture()
        with open(self.manifest, encoding="utf-8") as stream:
            manifest = json.load(stream)
        partition = next(item for item in manifest["artifacts"] if item["role"] == "partition-image")
        partition["compression"] = "gzip"
        with open(self.manifest, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream)

        authorization = []
        started = []
        with self.assertRaises(DiskRestoreError):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake", executables=self.executables,
                device_validator=lambda _path: True,
                runner=lambda _command, **_kwargs: SimpleNamespace(stdout="4096 disk 512 0\\n"),
                target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=lambda *args, **kwargs: started.append(args),
                pre_write_callback=lambda: authorization.append("authorized"),
            )
        self.assertEqual(authorization, [])
        self.assertEqual(started, [])

    def test_bundle_raw_range_decompression_failure_prevents_target_authorization_and_write(self):
        self._write_raw_partition_bundle_fixture()
        with open(self.manifest, encoding="utf-8") as stream:
            manifest = json.load(stream)
        boot_range = next(item for item in manifest["artifacts"] if item["role"] == "boot-area")
        boot_range["compression"] = "gzip"
        with open(self.manifest, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream)

        authorization = []
        started = []
        with self.assertRaisesRegex(DiskRestoreError, "RAW range decompression failed"):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake", executables=self.executables,
                device_validator=lambda _path: True,
                runner=lambda _command, **_kwargs: SimpleNamespace(stdout="4096 disk 512 0\\n"),
                target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=lambda *args, **kwargs: started.append(args),
                pre_write_callback=lambda: authorization.append("authorized"),
            )
        self.assertEqual(authorization, [])
        self.assertEqual(started, [])

    def test_bundle_payload_digest_failure_prevents_target_authorization_and_write(self):
        self._write_raw_partition_bundle_fixture()
        partition_path = os.path.join(self.temp.name, "partition.raw")
        with open(partition_path, "ab") as stream:
            stream.write(b"tamper")

        authorization = []
        started = []

        with self.assertRaisesRegex(DiskRestoreError, "stored artifact size|SHA-256"):
            restore_disk(
                self.manifest, self.temp.name, "/dev/fake",
                confirmation="ERASE /dev/fake", executables=self.executables,
                device_validator=lambda _path: True,
                runner=lambda _command, **_kwargs: SimpleNamespace(stdout="4096 disk 512 0\\n"),
                target_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=lambda *args, **kwargs: started.append(args),
                pre_write_callback=lambda: authorization.append("authorized"),
            )

        self.assertEqual(authorization, [])
        self.assertEqual(started, [])


if __name__ == "__main__":
    unittest.main()
