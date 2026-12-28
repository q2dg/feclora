"""Download and verify a complete Feclora image set from an HTTP(S) manifest."""
from __future__ import annotations

import os
import re
import shutil
import stat
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

from feclora.storage.http_image_source import (
    HTTPImageSourceError, download_http_image, validate_http_image_url,
)
from feclora.storage.image_manifest import ImageManifest, ManifestValidationError, MAX_MANIFEST_BYTES


class HTTPImageSetError(RuntimeError):
    """An HTTP image set is incomplete, invalid or unsafe."""


def download_http_image_set(
    manifest_url: str, image_id: str, destination: str | os.PathLike[str],
) -> dict[str, object]:
    """Download a manifest and all sibling artifacts into a private directory.

    The URL must name image_id.manifest.json. Artifact URLs are derived only
    from validated manifest basenames and must remain same-origin.
    """
    try:
        if not isinstance(image_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id):
            raise HTTPImageSetError("HTTP image identifier is invalid")
        validate_http_image_url(manifest_url)
        parsed = urlsplit(manifest_url)
        if parsed.query or not parsed.path.endswith(f"/{image_id}.manifest.json"):
            raise HTTPImageSetError(
                "HTTP source URL must directly name the image manifest and contain no query"
            )
        root = Path(destination)
        if not root.is_absolute() or not root.is_dir():
            raise HTTPImageSetError("HTTP image-set destination must be an existing private directory")
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise HTTPImageSetError("HTTP image-set destination must be a private, owned directory")
        manifest_path = root / f"{image_id}.manifest.json"
        download_http_image(manifest_url, manifest_path, max_bytes=MAX_MANIFEST_BYTES)
        manifest = ImageManifest.from_json(manifest_path.read_text(encoding="utf-8"))
        if manifest.image_id != image_id:
            raise HTTPImageSetError("HTTP manifest image identifier does not match the requested image")
        required_bytes = manifest_path.stat().st_size + sum(item.size_bytes for item in manifest.artifacts)
        if required_bytes > shutil.disk_usage(root).free:
            raise HTTPImageSetError("insufficient free space to stage the complete HTTP image set")
        origin = (parsed.scheme.lower(), parsed.hostname.lower(), parsed.port or (443 if parsed.scheme == "https" else 80))
        downloaded = []
        for artifact in manifest.artifacts:
            artifact_url = urlunsplit((
                parsed.scheme, parsed.netloc,
                parsed.path.rsplit("/", 1)[0] + "/" + quote(artifact.filename, safe=""),
                "", "",
            ))
            candidate = urlsplit(artifact_url)
            candidate_origin = (
                candidate.scheme.lower(), candidate.hostname.lower(),
                candidate.port or (443 if candidate.scheme == "https" else 80),
            )
            if candidate_origin != origin:
                raise HTTPImageSetError("HTTP artifact URL escaped the manifest origin")
            result = download_http_image(
                artifact_url, root / artifact.filename,
                expected_sha256=artifact.sha256, max_bytes=artifact.size_bytes,
            )
            if result["size_bytes"] != artifact.size_bytes:
                raise HTTPImageSetError(f"HTTP artifact size does not match manifest: {artifact.filename}")
            downloaded.append(artifact.filename)
        return {
            "image_id": image_id, "manifest_path": str(manifest_path),
            "artifacts": downloaded, "verified": True,
        }
    except (HTTPImageSourceError, ManifestValidationError, OSError, ValueError) as exc:
        raise HTTPImageSetError(f"cannot stage HTTP image set: {exc}") from exc
