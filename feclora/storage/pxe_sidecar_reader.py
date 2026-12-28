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
