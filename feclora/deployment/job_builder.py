"""Small, UI-independent builder for the visual remote deployment-job form."""

from __future__ import annotations

from typing import Any
import hashlib
import ipaddress
from uuid import uuid4

from .job import DeploymentJob


def multicast_network_settings(job_id: str) -> dict[str, Any]:
    """Derive a deterministic, administratively-scoped UDPcast group/port pair."""
    digest = hashlib.sha256(job_id.encode("ascii")).digest()
    group_index = int.from_bytes(digest[:4], "big") % 131072
    return {
        "multicast_group": str(ipaddress.IPv4Address(
            int(ipaddress.IPv4Address("239.192.0.0")) + group_index * 2
        )),
        "multicast_port": 1024 + (int.from_bytes(digest[4:8], "big") % 32256) * 2,
    }


def build_job_definition(
    *,
    operation: str,
    target_type: str,
    authorized_clients: str,
    transport: str = "unicast",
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
        "transport": transport,
        "start_policy": start_policy,
        "post_action": post_action,
        "confirm_destructive": bool(confirm_destructive),
    }
    if operation == "clone":
        payload["source_device"] = source_device.strip()
    if transport == "multicast":
        # The operator never has to allocate multicast addresses.
        payload.update(multicast_network_settings(payload["job_id"]))
    if repository_id.strip():
        payload["repository_id"] = repository_id.strip()
    if start_policy == "expected_clients":
        try:
            payload["expected_clients"] = int(expected_clients)
        except (TypeError, ValueError) as exc:
            raise ValueError("expected client count must be an integer") from exc
    if target_bindings.strip():
        bindings: dict[str, dict[str, str | None]] = {}
        for entry in target_bindings.split(","):
            if "=" not in entry:
                raise ValueError("target bindings must use MAC=WWN|SERIAL|PARTUUID")
            mac, identity = entry.split("=", 1)
            parts = identity.split("|")
            if len(parts) != 3:
                raise ValueError("target bindings must provide WWN|SERIAL|PARTUUID")
            mac = mac.strip().lower()
            if not mac or mac in bindings:
                raise ValueError("target bindings contain an empty or duplicate MAC")
            bindings[mac] = {
                "wwn": parts[0].strip() or None,
                "serial": parts[1].strip() or None,
                "partuuid": parts[2].strip() or None,
            }
        payload["target_bindings"] = bindings
    return DeploymentJob.from_dict(payload).to_dict()

