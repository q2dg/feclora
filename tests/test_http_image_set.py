import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from feclora.storage.http_image_set import HTTPImageSetError, download_http_image_set


class HTTPImageSetTests(unittest.TestCase):
    def test_downloads_manifest_and_each_declared_artifact(self):
        manifest = SimpleNamespace(
            image_id="golden",
            artifacts=[
                SimpleNamespace(filename="disk.raw", size_bytes=4, sha256="a" * 64),
                SimpleNamespace(filename="table.raw", size_bytes=3, sha256="b" * 64),
            ],
        )
        def download(url, destination, **kwargs):
            Path(destination).write_bytes(b"{}" if str(destination).endswith(".json") else b"data")
            return {"path": str(destination), "size_bytes": kwargs.get("max_bytes", 2), "sha256": kwargs.get("expected_sha256", "0" * 64)}
        with tempfile.TemporaryDirectory() as root:
            Path(root).chmod(0o700)
            with patch("feclora.storage.http_image_set.download_http_image", side_effect=download) as fetch, \
                 patch("feclora.storage.http_image_set.ImageManifest.from_json", return_value=manifest):
                result = download_http_image_set(
                    "https://images.example/releases/golden.manifest.json", "golden", root,
                )
        self.assertTrue(result["verified"])
        self.assertEqual(result["artifacts"], ["disk.raw", "table.raw"])
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(fetch.call_args_list[1].args[0], "https://images.example/releases/disk.raw")
        self.assertEqual(fetch.call_args_list[1].kwargs["expected_sha256"], "a" * 64)

    def test_rejects_manifest_url_with_query_or_wrong_filename(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root).chmod(0o700)
            for url in (
                "https://images.example/golden.manifest.json?token=secret",
                "https://images.example/other.manifest.json",
            ):
                with self.subTest(url=url), self.assertRaises(HTTPImageSetError):
                    download_http_image_set(url, "golden", root)


if __name__ == "__main__":
    unittest.main()
