import io
import os
import tempfile
import unittest

from feclora.storage.raw_range_capture import RawRangeCaptureError, capture_raw_disk_range


class FakeProcess:
    def __init__(self, payload, return_code):
        self.stdout = io.BytesIO(payload)
        self.return_code = return_code
        self.finished = False

    def poll(self):
        return self.return_code if self.finished else None

    def wait(self, timeout=None):
        self.finished = True
        return self.return_code

    def terminate(self):
        self.finished = True

    def kill(self):
        self.finished = True


class RawRangeCaptureTests(unittest.TestCase):
    def test_captures_exact_range_and_records_source_offsets(self):
        with tempfile.TemporaryDirectory() as repository:
            process = FakeProcess(b"range-data", 0)
            artifact = capture_raw_disk_range(
                "/dev/fake", 4096, 10, repository, "range.raw",
                executables={"dd": "/bin/dd"}, device_validator=lambda _path: True,
                source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                popen_factory=lambda *args, **kwargs: process,
            )
            self.assertEqual(artifact.size_bytes, 10)
            self.assertEqual(artifact.source_offset_bytes, 4096)
            self.assertEqual(artifact.source_length_bytes, 10)
            with open(os.path.join(repository, "range.raw"), "rb") as stream:
                self.assertEqual(stream.read(), b"range-data")

    def test_removes_published_artifact_when_dd_fails(self):
        with tempfile.TemporaryDirectory() as repository:
            process = FakeProcess(b"partial!", 7)
            with self.assertRaisesRegex(RawRangeCaptureError, "dd exited with status 7"):
                capture_raw_disk_range(
                    "/dev/fake", 0, 8, repository, "range.raw",
                    executables={"dd": "/bin/dd"}, device_validator=lambda _path: True,
                    source_safety_check=lambda _path: None, effective_uid=lambda: 0,
                    popen_factory=lambda *args, **kwargs: process,
                )
            self.assertFalse(os.path.exists(os.path.join(repository, "range.raw")))


if __name__ == "__main__":
    unittest.main()
