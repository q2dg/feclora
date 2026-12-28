"""Read PXE sidecar control documents from coordinator-managed repositories."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable


def read_repository_pxe_sidecar(
    repository_id: str,
    image_id: str,
    *,
    filesystem_context: Callable[..., Any],
    s3_manager_factory: Callable[[], Any],
    file_reader: Callable[..., bytes],
) -> tuple[bytes, bytes]:
    """Read only the manifest and sibling answer sidecar on the coordinator."""
    manifest_name = f"{image_id}.manifest.json"
    sidecar_name = f"{image_id}.answer.json"
    s3_manager = s3_manager_factory()
    s3_entries = {item["id"] for item in s3_manager.list()}
    if repository_id in s3_entries:
        usage_fd = s3_manager.acquire_usage_lock(repository_id)
        try:
            repository = s3_manager.repository(repository_id)
            from feclora.storage.image_manifest import MAX_MANIFEST_BYTES
            from feclora.network.pxe_sidecar import MAX_SIDECAR_BYTES
            manifest = repository.download_small_object(
                f"{image_id}/{manifest_name}", max_bytes=MAX_MANIFEST_BYTES,
            )
            sidecar = repository.download_small_object(
                f"{image_id}/{sidecar_name}", max_bytes=MAX_SIDECAR_BYTES,
            )
            return manifest, sidecar
        finally:
            import os
            os.close(usage_fd)

    with filesystem_context({"repository_id": repository_id}, write=False) as root:
        root = Path(root)
        from feclora.storage.image_manifest import MAX_MANIFEST_BYTES
        from feclora.network.pxe_sidecar import MAX_SIDECAR_BYTES
        manifest = file_reader(
            root / manifest_name, maximum=MAX_MANIFEST_BYTES,
            description="repository image manifest",
        )
        sidecar = file_reader(
            root / sidecar_name, maximum=MAX_SIDECAR_BYTES,
            description="repository PXE answer sidecar",
        )
        return manifest, sidecar


def discover_repository_pxe_sidecars(
    filesystem_repository_ids: list[str],
    *,
    filesystem_context: Callable[..., Any],
    s3_manager_factory: Callable[[], Any],
    file_reader: Callable[..., bytes],
) -> list[tuple[str, str, bytes, bytes]]:
    """Enumerate coordinator-managed repositories for image/answer sibling pairs.

    Only sidecar object/file names are enumerated. Each returned pair is then
    read through the same bounded, no-follow readers as explicit publication.
    Provider/listing errors propagate so a partial scan can never be mistaken
    for a unique unattended answer.
    """
    import re

    image_id_pattern = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
    candidates: set[tuple[str, str]] = set()
    for repository_id in filesystem_repository_ids:
        with filesystem_context({"repository_id": repository_id}, write=False) as root:
            names = {path.name for path in Path(root).iterdir()}
            for name in names:
                if not name.endswith(".answer.json"):
                    continue
                image_id = name[:-len(".answer.json")]
                if (image_id_pattern.fullmatch(image_id)
                        and f"{image_id}.manifest.json" in names):
                    candidates.add((repository_id, image_id))

    s3_manager = s3_manager_factory()
    for entry in s3_manager.list():
        repository_id = entry["id"]
        usage_fd = s3_manager.acquire_usage_lock(repository_id)
        try:
            repository = s3_manager.repository(repository_id)
            prefix = f"{repository.prefix}/" if repository.prefix else ""
            paginator = repository.client.get_paginator("list_objects_v2")
            keys = set()
            for page in paginator.paginate(
                Bucket=repository.config.bucket, Prefix=prefix,
            ):
                keys.update(
                    item.get("Key", "") for item in page.get("Contents", [])
                    if isinstance(item.get("Key"), str)
                )
            for key in keys:
                relative = key[len(prefix):] if key.startswith(prefix) else ""
                parts = relative.split("/")
                if len(parts) != 2 or not parts[1].endswith(".answer.json"):
                    continue
                image_id = parts[1][:-len(".answer.json")]
                manifest_key = prefix + image_id + "/" + image_id + ".manifest.json"
                if (image_id_pattern.fullmatch(image_id) and parts[0] == image_id
                        and manifest_key in keys):
                    candidates.add((repository_id, image_id))
        finally:
            import os
            os.close(usage_fd)

    if len(candidates) > 256:
        raise ValueError("PXE sidecar discovery exceeded the 256-candidate safety limit")
    results = []
    for repository_id, image_id in sorted(candidates):
        manifest, sidecar = read_repository_pxe_sidecar(
            repository_id, image_id,
            filesystem_context=filesystem_context,
            s3_manager_factory=s3_manager_factory,
            file_reader=file_reader,
        )
        results.append((repository_id, image_id, manifest, sidecar))
    return results
