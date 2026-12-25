"""Small, UI-independent builder for the visual remote deployment-job form."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from .job import DeploymentJob


def build_job_definition(
    *,
    operation: str,
    target_type: str,
    transport: str = "unicast",
    authorized_clients: str,
    image_id: str = "",
    source_device: str = "",
    repository_id: str = "",
    network_interface: str = "auto",
    start_policy: str = "manual",
    expected_clients: str = "",
    post_action: str = "none",
    confirm_destructive: bool = False,
    target_bindings: str = "",
    job_id: str | None = None,
) -> dict[str, Any]:
    """Build and validate a canonical schema-v1 job from operator form values.

    This is configuration validation, not authorization. The privileged API and
    Server still perform their own identity, readiness and destructive checks.
    """
    clients = [value.strip().lower() for value in authorized_clients.split(",") if value.strip()]
    payload: dict[str, Any] = {
        "schema_version": 1,
        "job_id": job_id or str(uuid4()),
        "operation": operation,
        "image_id": None if operation == "clone" else image_id.strip(),
        "target_type": target_type,
        "authorized_clients": clients,
        "network_interface": network_interface.strip() or "auto",
        "transport": "unicast",
        "start_policy": start_policy,
        "post_action": post_action,
        "confirm_destructive": bool(confirm_destructive),
    }
    if operation == "clone":
        payload["source_device"] = source_device.strip()
    if repository_id.strip():
        payload["repository_id"] = repository_id.strip()

