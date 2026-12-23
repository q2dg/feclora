import json
import os
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from feclora.storage.ddrescue_recovery import (
    DdrescueRecoveryError,
    parse_ddrescue_mapfile,
    recover_block_device,
    list_recovery_jobs,
)


class DdrescueMapfileTests(unittest.TestCase):
    def test_parses_complete_mapfile(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "map")
            with open(path, "w", encoding="ascii") as stream:
                stream.write("# Mapfile. Created by GNU ddrescue\n# current_pos current_status current_pass\n0x0 ? 1\n# pos size status\n0x0 0x100 +\n")
            summary = parse_ddrescue_mapfile(path, 256)
            self.assertTrue(summary.complete)
            self.assertEqual(summary.rescued_bytes, 256)

    def test_parses_degraded_mapfile_and_rejects_uncovered_ranges(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "map")
            with open(path, "w", encoding="ascii") as stream:
                stream.write("0x0 0x80 +\n0x80 0x80 -\n")
            summary = parse_ddrescue_mapfile(path, 256)
            self.assertFalse(summary.complete)
            self.assertEqual(summary.bad_sector_bytes, 128)
            with open(path, "w", encoding="ascii") as stream:
                stream.write("0x0 0x80 +\n")
            with self.assertRaisesRegex(DdrescueRecoveryError, "does not cover"):
                parse_ddrescue_mapfile(path, 256)


class DdrescueRecoveryTests(unittest.TestCase):
    def _runner(self, map_status):
        def run(command, **_kwargs):
            with open(command[-1], "w", encoding="ascii") as stream:
                stream.write(map_status)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return run

    def test_lists_completed_recovery_with_live_mapfile_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            recover_block_device(
                "/dev/test", "listed-job", directory,
                source_size_bytes=256, source_identity="major_minor:8:0",
                logical_sector_size=512, partition_table="none",
                executables={"ddrescue": "/usr/bin/ddrescue"},
                runner=self._runner("0x0 0x80 +\n0x80 0x80 -\n"),
                device_validator=lambda _path: True,
                identity_reader=lambda _path: "major_minor:8:0",
                source_safety_check=lambda _path: None,
            )
            jobs = list_recovery_jobs(directory)
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0]["job_id"], "listed-job")
            self.assertEqual(jobs[0]["state"], "degraded")
            self.assertEqual(jobs[0]["rescued_bytes"], 128)
            self.assertEqual(jobs[0]["unresolved_bytes"], 128)
            self.assertEqual(jobs[0]["progress_percent"], 50.0)

    def test_lists_invalid_metadata_without_exposing_its_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = os.path.join(directory, ".feclora-recovery-broken")
            os.mkdir(workspace, 0o700)
            with open(os.path.join(workspace, "job.json"), "w", encoding="utf-8") as stream:
                stream.write("{invalid")
            os.chmod(os.path.join(workspace, "job.json"), 0o600)
            jobs = list_recovery_jobs(directory)
            self.assertEqual(jobs, [{
                "job_id": "broken", "state": "metadata_invalid",
                "source_path": None, "source_size_bytes": None,
                "rescued_bytes": 0, "unresolved_bytes": None, "progress_percent": None,
            }])

    def test_complete_recovery_retains_mapfile_and_marks_job_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            result = recover_block_device(
                "/dev/test", "disk-recovery", directory,
                source_size_bytes=256, source_identity="major_minor:8:0", logical_sector_size=512, partition_table="none",
                executables={"ddrescue": "/usr/bin/ddrescue"},
                runner=self._runner("0x0 0x100 +\n"),
                device_validator=lambda _path: True,
                identity_reader=lambda _path: "major_minor:8:0",
                source_safety_check=lambda _path: None,
            )
            self.assertEqual(result.state, "completed")
            self.assertEqual(result.summary.rescued_bytes, 256)
            self.assertTrue(os.path.isfile(result.mapfile_path))
            with open(os.path.join(directory, ".feclora-recovery-disk-recovery", "job.json"),
                      encoding="utf-8") as stream:
                self.assertEqual(json.load(stream)["state"], "completed")

    def test_runs_direct_retry_pass_after_incomplete_first_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            commands = []
            maps = ["0x0 0x80 +\n0x80 0x80 -\n", "0x0 0x100 +\n"]
            def run(command, **_kwargs):
                commands.append(command)
                with open(command[-1], "w", encoding="ascii") as stream:
                    stream.write(maps.pop(0))
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            result = recover_block_device(
                "/dev/test", "retry-job", directory, source_size_bytes=256,
                source_identity="major_minor:8:0", logical_sector_size=512, partition_table="none", retry_passes=2,
                executables={"ddrescue": "/usr/bin/ddrescue"}, runner=run,
                device_validator=lambda _path: True,
                identity_reader=lambda _path: "major_minor:8:0",
                source_safety_check=lambda _path: None,
            )
            self.assertEqual(result.state, "completed")
            self.assertEqual(len(commands), 2)
            self.assertIn("--no-scrape", commands[0])
            self.assertIn("--direct", commands[1])
            self.assertIn("--retry-passes=2", commands[1])

    def test_source_identity_is_rechecked_after_the_final_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            identities = iter((
                "major_minor:8:0", "major_minor:8:0", "major_minor:8:1",
            ))

            def run(command, **_kwargs):
                with open(command[-1], "w", encoding="ascii") as stream:
                    stream.write("0x0 0x100 +\\n")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with self.assertRaisesRegex(DdrescueRecoveryError, "identity changed"):
                recover_block_device(
                    "/dev/test", "final-pass-identity-change", directory,
                    source_size_bytes=256, source_identity="major_minor:8:0",
                    logical_sector_size=512, partition_table="none", retry_passes=0,
                    executables={"ddrescue": "/usr/bin/ddrescue"}, runner=run,
                    device_validator=lambda _path: True,
                    identity_reader=lambda _path: next(identities),
                    source_safety_check=lambda _path: None,
                )

            workspace = os.path.join(directory, ".feclora-recovery-final-pass-identity-change")
            with open(os.path.join(workspace, "job.json"), encoding="utf-8") as stream:
                state = json.load(stream)
            self.assertEqual(state["state"], "interrupted")
            self.assertTrue(os.path.isfile(os.path.join(workspace, "recovery.map")))

    def test_source_identity_is_rechecked_before_each_retry_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            commands = []

            def run(command, **_kwargs):
                commands.append(command)
                with open(command[-1], "w", encoding="ascii") as stream:
                    stream.write("0x0 0x80 +\n0x80 0x80 -\n")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            identities = iter((
                "major_minor:8:0", "major_minor:8:0", "major_minor:8:1",
            ))
            with self.assertRaisesRegex(DdrescueRecoveryError, "identity changed"):
                recover_block_device(
                    "/dev/test", "identity-change-job", directory,
                    source_size_bytes=256, source_identity="major_minor:8:0",
                    logical_sector_size=512, partition_table="none", retry_passes=2,
                    executables={"ddrescue": "/usr/bin/ddrescue"}, runner=run,
                    device_validator=lambda _path: True,
                    identity_reader=lambda _path: next(identities),
                    source_safety_check=lambda _path: None,
                )

            self.assertEqual(len(commands), 1)
            workspace = os.path.join(directory, ".feclora-recovery-identity-change-job")
            with open(os.path.join(workspace, "job.json"), encoding="utf-8") as stream:
                state = json.load(stream)
            self.assertEqual(state["state"], "interrupted")
            self.assertTrue(os.path.isfile(os.path.join(workspace, "recovery.map")))

    def test_degraded_recovery_can_resume_with_same_source_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            kwargs = dict(
                source_path="/dev/test", job_id="disk-recovery", repository=directory,
                source_size_bytes=256, source_identity="major_minor:8:0", logical_sector_size=512, partition_table="none",
                executables={"ddrescue": "/usr/bin/ddrescue"},
                device_validator=lambda _path: True,
                identity_reader=lambda _path: "major_minor:8:0",
                source_safety_check=lambda _path: None,
            )
            first = recover_block_device(
                **kwargs, retry_passes=0,
                runner=self._runner("0x0 0x80 +\n0x80 0x80 -\n"),
            )
            self.assertEqual(first.state, "degraded")
            resumed = recover_block_device(
                **kwargs, retry_passes=0, resume=True,
                runner=self._runner("0x0 0x100 +\n"),
            )
            self.assertEqual(resumed.state, "completed")
            self.assertEqual(resumed.summary.bad_sector_bytes, 0)

    def test_timeout_preserves_mapfile_and_marks_job_interrupted(self):
        with tempfile.TemporaryDirectory() as directory:
            def timeout_runner(command, **_kwargs):
                with open(command[-1], "w", encoding="ascii") as stream:
                    stream.write("0x0 0x80 +\n0x80 0x80 -\n")
                raise subprocess.TimeoutExpired(command, 5)

            with self.assertRaises(DdrescueRecoveryError):
                recover_block_device(
                    "/dev/test", "timeout-job", directory, source_size_bytes=256,
                    source_identity="major_minor:8:0", logical_sector_size=512,
                    partition_table="none", retry_passes=0,
                    executables={"ddrescue": "/usr/bin/ddrescue"},
                    runner=timeout_runner,
                    device_validator=lambda _path: True,
                    identity_reader=lambda _path: "major_minor:8:0",
                    source_safety_check=lambda _path: None,
                )
            workspace = os.path.join(directory, ".feclora-recovery-timeout-job")
            with open(os.path.join(workspace, "job.json"), encoding="utf-8") as stream:
                state = json.load(stream)
            self.assertEqual(state["state"], "interrupted")
            jobs = list_recovery_jobs(directory)
            self.assertEqual(jobs[0]["rescued_bytes"], 128)
            self.assertEqual(jobs[0]["unresolved_bytes"], 128)

    def test_cancelled_ddrescue_process_is_terminated_and_job_remains_resumable(self):
        with tempfile.TemporaryDirectory() as directory:
            process = Mock()
            process.poll.side_effect = [None, None]
            process.wait.return_value = -15

            def start_process(command, **_kwargs):
                with open(command[-1], "w", encoding="ascii") as stream:
                    stream.write("0x0 0x80 +\n0x80 0x80 -\n")
                return process

            with patch(
                "feclora.storage.ddrescue_recovery.subprocess.Popen",
                side_effect=start_process,
            ), patch(
                "feclora.storage.ddrescue_recovery.time.sleep",
                side_effect=KeyboardInterrupt,
            ):
                with self.assertRaises(KeyboardInterrupt):
                    recover_block_device(
                        "/dev/test", "cancel-job", directory, source_size_bytes=256,
                        source_identity="major_minor:8:0", logical_sector_size=512,
                        partition_table="none", retry_passes=0,
                        executables={"ddrescue": "/usr/bin/ddrescue"},
                        device_validator=lambda _path: True,
                        identity_reader=lambda _path: "major_minor:8:0",
                        source_safety_check=lambda _path: None,
                    )

            process.terminate.assert_called_once_with()
            process.wait.assert_called_once()
            workspace = os.path.join(directory, ".feclora-recovery-cancel-job")
            with open(os.path.join(workspace, "job.json"), encoding="utf-8") as stream:
                self.assertEqual(json.load(stream)["state"], "interrupted")
            resumed = recover_block_device(
                "/dev/test", "cancel-job", directory, source_size_bytes=256,
                source_identity="major_minor:8:0", logical_sector_size=512,
                partition_table="none", retry_passes=0,
                executables={"ddrescue": "/usr/bin/ddrescue"},
                runner=self._runner("0x0 0x100 +\n"),
                device_validator=lambda _path: True,
                identity_reader=lambda _path: "major_minor:8:0",
                source_safety_check=lambda _path: None,
                resume=True,
            )
            self.assertEqual(resumed.state, "completed")

    def test_recovery_reports_mapfile_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            progress = []
            result = recover_block_device(
                "/dev/test", "progress-job", directory, source_size_bytes=256,
                source_identity="major_minor:8:0", logical_sector_size=512, partition_table="none", retry_passes=0,
                executables={"ddrescue": "/usr/bin/ddrescue"},
                runner=self._runner("0x0 0x100 +\n"),
                device_validator=lambda _path: True,
                identity_reader=lambda _path: "major_minor:8:0",
                source_safety_check=lambda _path: None,
                progress_callback=lambda done, total: progress.append((done, total)),
            )
            self.assertEqual(result.state, "completed")
            self.assertEqual(progress, [(256, 256)])

    def test_resume_accepts_same_wwn_after_device_path_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            first = recover_block_device(
                "/dev/sda", "stable-disk", directory, source_size_bytes=256,
                source_identity="wwn:naa.5000c50012345678", logical_sector_size=512, partition_table="none", retry_passes=0,
                executables={"ddrescue": "/usr/bin/ddrescue"},
                runner=self._runner("0x0 0x100 +\n"),
                device_validator=lambda _path: True,
                identity_reader=lambda _path: "wwn:naa.5000c50012345678",
                source_safety_check=lambda _path: None,
            )
            resumed = recover_block_device(
                "/dev/sdb", "stable-disk", directory, source_size_bytes=256,
                source_identity="wwn:naa.5000c50012345678", logical_sector_size=512, partition_table="none", retry_passes=0, resume=True,
                executables={"ddrescue": "/usr/bin/ddrescue"},
                runner=self._runner("0x0 0x100 +\n"),
                device_validator=lambda _path: True,
                identity_reader=lambda _path: "wwn:naa.5000c50012345678",
                source_safety_check=lambda _path: None,
            )
            self.assertEqual(first.state, "completed")
            self.assertEqual(resumed.state, "completed")

    def test_resume_rejects_truncated_recovery_image(self):
        with tempfile.TemporaryDirectory() as directory:
            kwargs = dict(
                source_path="/dev/test", job_id="disk-recovery", repository=directory,
                source_size_bytes=256, source_identity="major_minor:8:0", logical_sector_size=512, partition_table="none",
                executables={"ddrescue": "/usr/bin/ddrescue"},
                device_validator=lambda _path: True,
                identity_reader=lambda _path: "major_minor:8:0",
                source_safety_check=lambda _path: None,
                retry_passes=0, runner=self._runner("0x0 0x100 +\n"),
            )
            result = recover_block_device(**kwargs)
            os.truncate(result.image_path, 128)
            with self.assertRaisesRegex(DdrescueRecoveryError, "size does not match"):
                recover_block_device(**{**kwargs, "resume": True})

    def test_resume_rejects_different_kernel_device_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            kwargs = dict(
                source_path="/dev/test", job_id="disk-recovery", repository=directory,
                source_size_bytes=256, source_identity="major_minor:8:0", logical_sector_size=512, partition_table="none",
                executables={"ddrescue": "/usr/bin/ddrescue"},
                device_validator=lambda _path: True,
                identity_reader=lambda _path: "major_minor:8:0",
                source_safety_check=lambda _path: None,
                retry_passes=0, runner=self._runner("0x0 0x100 +\n"),
            )
            recover_block_device(**kwargs)
            with self.assertRaisesRegex(DdrescueRecoveryError, "identity changed"):
                recover_block_device(
                    **{**kwargs, "identity_reader": lambda _path: "major_minor:8:1"}, resume=True,
                )

    def test_rejects_resume_with_different_source_size(self):
        with tempfile.TemporaryDirectory() as directory:
            kwargs = dict(
                source_path="/dev/test", job_id="disk-recovery", repository=directory,
                source_size_bytes=256, source_identity="major_minor:8:0", logical_sector_size=512, partition_table="none",
                executables={"ddrescue": "/usr/bin/ddrescue"},
                device_validator=lambda _path: True,
                identity_reader=lambda _path: "major_minor:8:0",
                source_safety_check=lambda _path: None,
                retry_passes=0, runner=self._runner("0x0 0x100 +\n"),
            )
            recover_block_device(**kwargs)
            with self.assertRaisesRegex(DdrescueRecoveryError, "source_size_bytes"):
                recover_block_device(**{**kwargs, "source_size_bytes": 512}, resume=True)


if __name__ == "__main__":
    unittest.main()
