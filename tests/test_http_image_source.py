import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from feclora.storage.http_image_source import (
    HTTPImageSourceError, download_http_image, validate_http_image_url,
)


class Response:
    status = 200

    def __init__(self, data, headers=None):
        self.data = data
        self.headers = headers or {}
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        return False
    def read(self, size):
        value, self.data = self.data[:size], self.data[size:]
        return value


class Opener:
    def __init__(self, response):
        self.response = response
    def open(self, _request, timeout):
        self.timeout = timeout
        return self.response


class HTTPImageSourceTests(unittest.TestCase):
    def test_accepts_http_and_https_without_inline_credentials(self):
        self.assertEqual(validate_http_image_url("https://images.example/image.partclone"), "https://images.example/image.partclone")
        self.assertEqual(validate_http_image_url("http://10.0.0.5/image.raw"), "http://10.0.0.5/image.raw")
        for url in ("ftp://images.example/image", "https://user:pass@images.example/image",
                    "https:///image", "https://images.example/image#fragment"):
            with self.subTest(url=url), self.assertRaises(HTTPImageSourceError):
                validate_http_image_url(url)

    def test_downloads_atomically_and_checks_digest(self):
        data = b"feclora image payload"
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "image.partclone"
            result = download_http_image(
                "https://images.example/image", target,
                expected_sha256=hashlib.sha256(data).hexdigest(),
                opener=Opener(Response(data, {"Content-Length": str(len(data))})),
            )
            self.assertEqual(target.read_bytes(), data)
            self.assertEqual(result["size_bytes"], len(data))
            self.assertEqual(result["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_rejects_size_limit_and_digest_mismatch_without_leaving_file(self):
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "image"
            with self.assertRaises(HTTPImageSourceError):
                download_http_image("https://images.example/image", target, max_bytes=3,
                                    opener=Opener(Response(b"four")))
            self.assertFalse(target.exists())
            with self.assertRaisesRegex(HTTPImageSourceError, "SHA-256"):
                download_http_image("https://images.example/image", target, expected_sha256="0" * 64,
                                    opener=Opener(Response(b"image")))
            self.assertFalse(target.exists())

    def test_rejects_redirects_and_existing_destination(self):
        class RedirectOpener:
            def open(self, *_args, **_kwargs):
                raise HTTPImageSourceError("HTTP image redirects are not accepted")
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "image"
            with self.assertRaisesRegex(HTTPImageSourceError, "redirects"):
                download_http_image("https://images.example/image", target, opener=RedirectOpener())
            target.write_bytes(b"existing")
            with self.assertRaisesRegex(HTTPImageSourceError, "already exists"):
                download_http_image("https://images.example/image", target, opener=Opener(Response(b"x")))


if __name__ == "__main__":
    unittest.main()
