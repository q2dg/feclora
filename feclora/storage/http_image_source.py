"""Bounded HTTP(S) image download into a private staging file."""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


class HTTPImageSourceError(RuntimeError):
    """An HTTP image source could not be downloaded safely."""


_MAX_IMAGE_BYTES = 16 * 1024**4
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        raise HTTPImageSourceError("HTTP image redirects are not accepted; use the final HTTPS URL")


def validate_http_image_url(url: str) -> str:
    if not isinstance(url, str) or len(url) > 4096 or any(ord(char) < 0x21 for char in url):
        raise HTTPImageSourceError("image URL is invalid")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise HTTPImageSourceError("image URL is malformed") from exc
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise HTTPImageSourceError("image URL must be HTTP(S), include a host and contain no inline credentials")
    if parsed.fragment or (port is not None and not 1 <= port <= 65535):
        raise HTTPImageSourceError("image URL contains unsupported components")
    return url


def download_http_image(
    url: str, destination: str | os.PathLike[str], *,
    expected_sha256: str | None = None, max_bytes: int = _MAX_IMAGE_BYTES,
    opener=None,
) -> dict[str, int | str]:
    """Download one artifact without redirects, with a byte limit and optional digest."""
    validate_http_image_url(url)
    if (isinstance(max_bytes, bool) or not isinstance(max_bytes, int)
            or not 1 <= max_bytes <= _MAX_IMAGE_BYTES):
        raise HTTPImageSourceError("image size limit is invalid")
    if expected_sha256 is not None and (
        not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256)
    ):
        raise HTTPImageSourceError("expected SHA-256 must be 64 lowercase hexadecimal characters")
    target = Path(destination)
    if not target.is_absolute():
        raise HTTPImageSourceError("image destination must be an absolute path")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        parent_info = target.parent.stat()
        if not target.parent.is_dir() or parent_info.st_uid != os.geteuid() or parent_info.st_mode & 0o077:
            raise HTTPImageSourceError("image staging directory must be private and owned by the effective user")
        if target.exists() or target.is_symlink():
            raise HTTPImageSourceError("image destination already exists")
        client = opener or urllib.request.build_opener(_NoRedirect)
        request = urllib.request.Request(url, headers={"Accept-Encoding": "identity", "User-Agent": "Feclora/1"})
        response = client.open(request, timeout=30)
        with response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise HTTPImageSourceError(f"image server returned HTTP status {status}")
            length = response.headers.get("Content-Length")
            if length is not None:
                if not length.isascii() or not length.isdecimal() or int(length) > max_bytes:
                    raise HTTPImageSourceError("image response exceeds the configured size limit")
            fd, temporary = tempfile.mkstemp(prefix=".feclora-http-", dir=target.parent)
            digest = hashlib.sha256()
            total = 0
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            raise HTTPImageSourceError("image response exceeds the configured size limit")
                        digest.update(chunk)
                        stream.write(chunk)
                    if total == 0:
                        raise HTTPImageSourceError("image response is empty")
                    stream.flush()
                    os.fsync(stream.fileno())
                actual = digest.hexdigest()
                if expected_sha256 is not None and actual != expected_sha256:
                    raise HTTPImageSourceError("downloaded image SHA-256 does not match the expected digest")
                os.link(temporary, target)
                os.unlink(temporary)
                return {"path": str(target), "size_bytes": total, "sha256": actual}
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
    except HTTPImageSourceError:
        raise
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        raise HTTPImageSourceError(f"cannot download HTTP image: {exc}") from exc
