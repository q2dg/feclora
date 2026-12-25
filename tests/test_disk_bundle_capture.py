import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from feclora.storage import disk_bundle_capture as bundle
from feclora.storage.artifact_writer import write_artifact


class DiskBundleCaptureTests(unittest.TestCase):
    def test_partition_failure_discards_staged_bundle_without_publishing(self):
        with tempfile.TemporaryDirectory() as repository:
            geometry = {"blockdevices": [{"size": "4096", "log-sec": "512", "pttype": "dos"}]}
            tree = {"blockdevices": [{
                "name": "/dev/fake", "type": "disk",
                "children": [{
                    "name": "/dev/fake1", "type": "part", "partn": 1,
                    "fstype": None, "parttype": "83", "partuuid": None, "label": None,
                }],
            }]}
            table = "label: dos\\nunit: sectors\\n/dev/fake1 : start=1, size=2, type=83\\n"

            def runner(command, **kwargs):
                if "SIZE,LOG-SEC,PTTYPE" in command:
                    output = json.dumps(geometry)
                elif command[-2:] == ["--dump", "/dev/fake"]:
                    output = table
                else:
                    output = json.dumps(tree)
                return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")

            def raw_range(source, offset, length, repo, filename, **kwargs):
                return write_artifact(
                    repo, filename, io.BytesIO(b"R" * length),
                    role="boot-area", image_format="raw",
                    source_offset_bytes=offset, source_length_bytes=length,
                )

            with patch.object(
                bundle, "capture_partition",
                side_effect=bundle.CaptureError("simulated partition read failure"),
            ), patch.object(bundle, "capture_raw_disk_range", side_effect=raw_range):
                with self.assertRaisesRegex(bundle.DiskBundleCaptureError, "partition 1 capture failed"):
                    bundle.capture_disk_bundle(
                        "/dev/fake", "failed-bundle", repository,
                        executables={"lsblk": "lsblk", "sfdisk": "sfdisk", "dd": "dd"},
                        runner=runner, device_validator=lambda _path: True,
                        source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                    )

            self.assertEqual(os.listdir(repository), [])

    def test_publishes_manifest_last(self):
        with tempfile.TemporaryDirectory() as repository:
            geometry = {"blockdevices": [{"size": "4096", "log-sec": "512", "pttype": "dos"}]}
            tree = {"blockdevices": [{
                "name": "/dev/fake",
                "type": "disk",
                "children": [{
                    "name": "/dev/fake1", "type": "part", "partn": 1,
                    "fstype": None, "parttype": "83", "partuuid": None, "label": None,
                }],
            }]}
            table = "label: dos\nunit: sectors\n/dev/fake1 : start=1, size=2, type=83\n"

            def runner(command, **kwargs):
                if "SIZE,LOG-SEC,PTTYPE" in command:
                    output = json.dumps(geometry)
                elif command[-2:] == ["--dump", "/dev/fake"]:
                    output = table
                else:
                    output = json.dumps(tree)
                return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")

            def partition_capture(source, fs, repo, filename, partition_id, *args, **kwargs):
                return write_artifact(
                    repo, filename, io.BytesIO(b"P" * 1024),
                    role="partition-image", image_format="raw", partition_id=partition_id,
                )

            def raw_range(source, offset, length, repo, filename, **kwargs):
                return write_artifact(
                    repo, filename, io.BytesIO(b"R" * length),
                    role="boot-area", image_format="raw",
                    source_offset_bytes=offset, source_length_bytes=length,
                    compression=kwargs.get("compression", "none"),
                    compression_level=kwargs.get("compression_level"),
                )

            with patch.object(bundle, "capture_partition", side_effect=partition_capture), patch.object(
                bundle, "capture_raw_disk_range", side_effect=raw_range
            ):
                manifest = bundle.capture_disk_bundle(
                    "/dev/fake", "test-bundle", repository,
                    executables={"lsblk": "lsblk", "sfdisk": "sfdisk", "dd": "dd"},
                    runner=runner, device_validator=lambda _path: True,
                    source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                )

            self.assertEqual(manifest.image_type, "disk")
            self.assertEqual(len(manifest.partitions), 1)
            self.assertEqual(
                {item.role for item in manifest.artifacts},
                {"partition-table", "partition-image", "boot-area"},
            )
            self.assertTrue(os.path.isfile(os.path.join(repository, "test-bundle.manifest.json")))
            self.assertEqual(
                [name for name in os.listdir(repository) if name.startswith(".feclora-disk-bundle-")],
                [],
            )


if __name__ == "__main__":
    unittest.main()
