import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from feclora.api import _execute_operation
from feclora.storage.local_operations import SCHEMA_VERSION, LocalOperationError, validate_definition


class HTTPRestoreSourceTests(unittest.TestCase):
    def test_durable_restore_definition_accepts_url_without_repository(self):
        definition = {
            "schema_version": SCHEMA_VERSION,
            "operation_id": "00000000-0000-4000-8000-000000000001",
            "action": "restore_disk",
            "params": {
                "image_id": "golden", "target": "/dev/sdz",
                "confirmation": "ERASE /dev/sdz",
                "image_url": "https://images.example/golden.manifest.json",
            },
        }
        self.assertEqual(validate_definition(definition)["params"], definition["params"])
        definition["params"]["repository_id"] = "primary"
        with self.assertRaises(LocalOperationError):
            validate_definition(definition)

    def test_restore_accepts_http_manifest_source_without_repository_id(self):
        image = SimpleNamespace(
            image_id="golden", image_type="disk",
            artifacts=[SimpleNamespace(encryption="none")],
        )
        with tempfile.TemporaryDirectory() as root:
            manifest_path = Path(root) / "golden.manifest.json"
            manifest_path.write_text("{}", encoding="utf-8")

            @contextmanager
            def repository_context(params, **kwargs):
                self.assertEqual(params["image_url"], "https://images.example/golden.manifest.json")
                self.assertNotIn("repository_id", params)
                yield Path(root)

            with patch("feclora.api._operation_repository_context", repository_context), \
                 patch("feclora.api._device", return_value="/dev/sdz"), \
                 patch("feclora.api._assert_local_repository_device_separation"), \
                 patch("feclora.api._image_manifest", return_value=manifest_path), \
                 patch("feclora.storage.image_manifest.ImageManifest.from_json", return_value=image), \
                 patch("feclora.storage.disk_restore.restore_disk") as restore, \
                 patch("feclora.api._emit"):
                result = _execute_operation(
                    "restore_disk",
                    {
                        "image_id": "golden", "target": "/dev/sdz",
                        "confirmation": "ERASE /dev/sdz",
                        "image_url": "https://images.example/golden.manifest.json",
                    },
                    "http-restore-test",
                )
        restore.assert_called_once()
        self.assertEqual(result["image_id"], "golden")
        self.assertTrue(result["verified"])


if __name__ == "__main__":
    unittest.main()
