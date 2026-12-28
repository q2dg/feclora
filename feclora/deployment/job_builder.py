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
    authorized_clients: str = "",
    transport: str = "unicast",
    image_id: str = "",
    source_device: str = "",
    repository_id: str = "",
    image_url: str = "",
    network_interface: str = "auto",
    start_policy: str = "manual",
    expected_clients: str = "",
    post_action: str = "none",
    confirm_destructive: bool = False,
    target_bindings: str = "",
    boot_method: str = "iso",
    admission_mode: str | None = None,
    max_clients: int | None = None,
    max_duration_seconds: int | None = None,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Build and validate a canonical schema-v2 job from operator form values.

    This is configuration validation, not authorization. The privileged API and
    Server still perform their own identity, readiness and destructive checks.
    """
    if operation == "save" and not repository_id.strip():
        raise ValueError("remote save jobs require a Client-side repository ID")
    if boot_method not in {"iso", "pxe"}:
        raise ValueError("boot method must be ISO or PXE")
    if boot_method == "pxe":
        if operation != "restore" or admission_mode not in {"interactive", "unattended"}:
            raise ValueError("PXE jobs require restore and an interactive or unattended admission mode")
        if target_bindings.strip() or authorized_clients.strip():
            raise ValueError("PXE jobs use dynamic admission and do not accept MAC allowlists or target bindings")
        if max_clients is None and max_duration_seconds is None:
            raise ValueError("PXE jobs require a client limit, a time limit, or both")
        start_policy = "automatic" if admission_mode == "unattended" else "manual"
        network_interface = "auto"
    else:
        admission_mode = None
        max_clients = None
        max_duration_seconds = None
    clients = [] if boot_method == "pxe" else [value.strip().lower() for value in authorized_clients.split(",") if value.strip()]
    payload: dict[str, Any] = {
        "schema_version": 2,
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
        "boot_method": boot_method,
    }
    if boot_method == "pxe":
        payload.update({
            "admission_mode": admission_mode,
            "max_clients": max_clients,
            "max_duration_seconds": max_duration_seconds,
        })
    if operation == "clone":
        payload["source_device"] = source_device.strip()
    if transport in {"multicast", "auto"}:
        # The operator never has to allocate multicast addresses.
        payload.update(multicast_network_settings(payload["job_id"]))
    if repository_id.strip():
        payload["repository_id"] = repository_id.strip()
    if image_url.strip():
        payload["image_url"] = image_url.strip()
    if start_policy == "expected_clients":
        try:
            payload["expected_clients"] = int(expected_clients)
        except (TypeError, ValueError) as exc:
            raise ValueError("expected client count must be an integer") from exc
    if target_bindings.strip() and boot_method != "pxe":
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

