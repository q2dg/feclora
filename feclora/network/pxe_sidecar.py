"""Validate a same-origin PXE answer sidecar against its image manifest."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from feclora.network.pxe_answer import MAX_ANSWER_BYTES, PXEAnswerError, parse_pxe_answer
from feclora.storage.image_manifest import ImageManifest, ManifestValidationError, MAX_MANIFEST_BYTES

MAX_SIDECAR_BYTES = MAX_ANSWER_BYTES
_IMAGE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class PXEImageSidecarError(ValueError):
    """A same-origin PXE answer sidecar is invalid or does not match its image."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PXEImageSidecarError(f"duplicate sidecar field: {key}")
        result[key] = value
    return result


def parse_pxe_image_sidecar(
    raw: bytes, manifest: bytes, image_id: str,
) -> dict[str, object]:
    """Return a validated DeploymentJob only when the sidecar binds to manifest bytes.

    Sidecar format:
      {"schema_version": 1, "manifest_sha256": "<hex>", "job": <DeploymentJob>}
    Its filename is <image_id>.answer.json and it must be read from the exact
    origin/path used for <image_id>.manifest.json.
    """
    if not isinstance(image_id, str) or not _IMAGE_ID.fullmatch(image_id):
        raise PXEImageSidecarError("image identifier is invalid")
    if not isinstance(manifest, bytes) or not 1 <= len(manifest) <= MAX_MANIFEST_BYTES:
        raise PXEImageSidecarError("image manifest is unavailable or exceeds the 1 MiB size limit")
    try:
        parsed_manifest = ImageManifest.from_json(manifest.decode("utf-8"))
    except (UnicodeError, ManifestValidationError) as exc:
        raise PXEImageSidecarError(f"image manifest is invalid: {exc}") from exc
    if parsed_manifest.image_id != image_id:
        raise PXEImageSidecarError("manifest image_id does not match the requested image identifier")
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_SIDECAR_BYTES:
        raise PXEImageSidecarError("PXE image sidecar has an invalid size")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except PXEImageSidecarError:
        raise
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise PXEImageSidecarError("PXE image sidecar is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict) or set(value) != {
        "schema_version", "manifest_sha256", "job",
    }:
        raise PXEImageSidecarError("PXE image sidecar has an invalid schema")
    if isinstance(value["schema_version"], bool) or value["schema_version"] != 1:
        raise PXEImageSidecarError("unsupported PXE image sidecar schema")
    expected = hashlib.sha256(manifest).hexdigest()
    digest = value["manifest_sha256"]
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest) or digest != expected:
        raise PXEImageSidecarError("PXE answer does not match the selected image manifest digest")
    job = value["job"]
    if not isinstance(job, dict):
        raise PXEImageSidecarError("PXE image sidecar job must be an object")
    try:
        answer = parse_pxe_answer(json.dumps(job, sort_keys=True, separators=(",", ":")))
    except PXEAnswerError as exc:
        raise PXEImageSidecarError(f"PXE image sidecar job is invalid: {exc}") from exc
    if parsed_manifest.image_type != "disk" or answer.get("target_type") != "disk":
        raise PXEImageSidecarError("PXE unattended image sidecars require a whole-disk manifest and disk target")
    if answer.get("boot_method") != "pxe":
        raise PXEImageSidecarError("PXE image sidecars require a PXE boot DeploymentJob")
    if answer.get("image_id") != image_id:
        raise PXEImageSidecarError("PXE image sidecar image_id does not match its manifest filename")
    return answer
