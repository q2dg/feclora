"""Small, UI-independent builder for the visual remote deployment-job form."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from .job import DeploymentJob


def build_job_definition(
    *,
    operation: str,
    target_type: str,
    transport: str,
    authorized_clients: str,
    image_id: str = "",
    source_device: str = "",
    repository_id: str = "",
    network_interface: str = "auto",
    start_policy: str = "manual",
    expected_clients: str = "",
    multicast_group: str = "",
    multicast_port: str = "",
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
        "transport": transport,
        "start_policy": start_policy,
        "post_action": post_action,
        "confirm_destructive": bool(confirm_destructive),
    }
    if operation == "clone":
        payload["source_device"] = source_device.strip()
    if repository_id.strip():
        payload["repository_id"] = repository_id.strip()
    if transport == "multicast":
        payload["multicast_group"] = multicast_group.strip()
        try:
            payload["multicast_port"] = int(multicast_port)
        except (TypeError, ValueError):
            payload["multicast_port"] = multicast_port
    if start_policy == "expected_clients":
        try:
            payload["expected_clients"] = int(expected_clients)
        except (TypeError, ValueError):
            payload["expected_clients"] = expected_clients
    if target_bindings.strip():
        bindings: dict[str, dict[str, str | None]] = {}
        for item in target_bindings.split(";"):
            item = item.strip()
            if not item:
                continue
            if "=" not in item:
                raise ValueError("Each target binding must use MAC=WWN|SERIAL|PARTUUID")
            mac, identity = item.split("=", 1)
            fields = identity.split("|")
            if len(fields) != 3:
                raise ValueError("Each target binding must contain WWN|SERIAL|PARTUUID (leave unused values empty)")
            wwn, serial, partuuid = (value.strip() or None for value in fields)
            if mac.strip().lower() in bindings:
                raise ValueError("A Client MAC may have only one target binding")
            bindings[mac.strip().lower()] = {"wwn": wwn, "serial": serial, "partuuid": partuuid}
        payload["target_bindings"] = bindings

    job = DeploymentJob.from_dict(payload).to_dict()
    if transport != "multicast":
        job.pop("multicast_group", None)
        job.pop("multicast_port", None)
    return job
