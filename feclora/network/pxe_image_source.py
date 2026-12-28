"""Fetch and validate an unattended PXE answer beside its image manifest."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from feclora.network.pxe_sidecar import PXEImageSidecarError, parse_pxe_image_sidecar

MAX_MANIFEST_BYTES = 1024 * 1024
_IMAGE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class PXEImageSourceError(ValueError):
    """The image manifest or its same-origin unattended answer is unavailable."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _download(url: str, *, maximum: int, label: str) -> bytes:
    request = Request(url, headers={
        "Accept": "application/json",
        "User-Agent": "Feclora-PXE-Image-Answer/1",
    })
    try:
        with build_opener(_NoRedirect).open(request, timeout=10.0) as response:
            if response.status != 200:
                raise PXEImageSourceError(f"{label} server returned HTTP {response.status}")
            declared = response.headers.get("Content-Length")
            if declared is not None and (not declared.isdigit() or int(declared) > maximum):
                raise PXEImageSourceError(f"{label} exceeds the {maximum}-byte size limit")
            raw = response.read(maximum + 1)
    except PXEImageSourceError:
        raise
    except Exception as exc:
        raise PXEImageSourceError(f"cannot download {label}: {exc}") from exc
    if not 1 <= len(raw) <= maximum:
        raise PXEImageSourceError(f"{label} must be between 1 byte and {maximum} bytes")
    return raw


def load_pxe_image_sidecar_details(
    manifest_url: str, image_id: str,
) -> tuple[dict[str, object], str]:
    """Fetch sibling files and return the validated job plus exact manifest SHA-256."""
    if not isinstance(image_id, str) or not _IMAGE_ID.fullmatch(image_id):
        raise PXEImageSourceError("image identifier is invalid")
    if not isinstance(manifest_url, str) or len(manifest_url) > 4096:
        raise PXEImageSourceError("manifest URL is invalid")
    parsed = urlsplit(manifest_url)
    expected_name = image_id + ".manifest.json"
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment
            or any(ord(char) < 32 for char in manifest_url)
            or parsed.path.rsplit("/", 1)[-1] != expected_name):
        raise PXEImageSourceError(
            "manifest URL must identify <image_id>.manifest.json without credentials, query or fragment"
        )
    manifest = _download(manifest_url, maximum=MAX_MANIFEST_BYTES, label="image manifest")
    sidecar_path = parsed.path.rsplit("/", 1)[0] + "/" + image_id + ".answer.json"
    sidecar_url = urlunsplit((parsed.scheme, parsed.netloc, sidecar_path, "", ""))
    sidecar = _download(sidecar_url, maximum=64 * 1024, label="PXE image sidecar")
    try:
        job = parse_pxe_image_sidecar(sidecar, manifest, image_id)
    except PXEImageSidecarError as exc:
        raise PXEImageSourceError(str(exc)) from exc
    return job, hashlib.sha256(manifest).hexdigest()


def load_pxe_image_sidecar(manifest_url: str, image_id: str) -> dict[str, object]:
    """Fetch and validate a sibling answer document."""
    job, _manifest_sha256 = load_pxe_image_sidecar_details(manifest_url, image_id)
    return job
