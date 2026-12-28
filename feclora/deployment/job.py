"""Validated deployment-job contract shared by feclora Server and Client modes.

This module validates configuration only. It performs no networking, storage I/O,
service activation, or destructive operation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import ipaddress
import math
import os
import re
from urllib.parse import urlsplit
from typing import Any
from uuid import UUID


class JobValidationError(ValueError):
    """Raised when a deployment job is malformed or unsafe."""


def _reject_json_constant(value: str) -> None:
    raise JobValidationError(f"non-finite JSON number is not permitted: {value}")


def _parse_finite_json_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise JobValidationError("non-finite JSON number is not permitted")
    return number


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject ambiguous duplicate keys at every level of a job document."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise JobValidationError(f"Duplicate job field: {key}")
        result[key] = value
    return result


_MAC_RE = re.compile(r"^(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")
_INTERFACE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,15}$")
_IMAGE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_JOB_ID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")
_ALLOWED_FIELDS = {
    "schema_version",
    "job_id",
    "operation",
    "image_id",
    "target_type",
    "authorized_clients",
    "network_interface",
    "transport",
    "multicast_group",
    "multicast_port",
    "start_policy",
    "expected_clients",
    "start_deadline",
    "source_device",
    "repository_id",
    "image_url",
    "target_bindings",
    "post_action",
    "boot_method",
    "confirm_destructive",
    "coordinator_address",
    "coordinator_port",
    "admission_mode",
    "max_clients",
    "max_duration_seconds",
    "source_size_bytes",
    "logical_sector_size",
}


@dataclass(frozen=True)
class DeploymentJob:
    """Immutable, validated job description; never an authorization credential."""

    job_id: str
    operation: str
    image_id: str | None
    authorized_clients: tuple[str, ...]
    network_interface: str
    transport: str
    multicast_group: str | None
    multicast_port: int | None
    start_policy: str
    expected_clients: int | None
    start_deadline: str | None
    target_type: str = "disk"
    schema_version: int = 2
    source_device: str | None = None
    repository_id: str | None = None
    image_url: str | None = None
    target_bindings: tuple[tuple[str, str | None, str | None, str | None], ...] = ()
    post_action: str = "none"
    boot_method: str = "iso"
    confirm_destructive: bool = False
    coordinator_address: str | None = None
    coordinator_port: int | None = None
    admission_mode: str | None = None
    max_clients: int | None = None
    max_duration_seconds: int | None = None
    source_size_bytes: int | None = None
    logical_sector_size: int | None = None

    @property
    def minimum_ready_clients(self) -> int:
        """Minimum READY peers required before the explicit Server arm action."""
        if self.boot_method == "pxe":
            return 1
        if self.start_policy == "expected_clients":
            return int(self.expected_clients or 0)
        if self.start_policy == "deadline":
            return 1
        return len(self.authorized_clients)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "DeploymentJob":
        if not isinstance(payload, dict):
            raise JobValidationError("Job document must be a JSON object")
        unknown = set(payload) - _ALLOWED_FIELDS
        missing = _ALLOWED_FIELDS - set(payload) - {
            "multicast_group", "multicast_port", "expected_clients", "start_deadline", "target_type" , "source_device", "repository_id", "target_bindings", "post_action", "boot_method", "confirm_destructive", "coordinator_address", "coordinator_port", "admission_mode", "max_clients", "max_duration_seconds", "source_size_bytes", "logical_sector_size", "image_url"
        }
        if unknown:
            raise JobValidationError(f"Unknown job fields: {', '.join(sorted(unknown))}")
        if missing:
            raise JobValidationError(f"Missing job fields: {', '.join(sorted(missing))}")

        if isinstance(payload.get("schema_version"), bool) or payload.get("schema_version") != 2:
            raise JobValidationError("Unsupported deployment job schema_version")

        job_id = payload.get("job_id")
        if not isinstance(job_id, str) or not _JOB_ID_RE.fullmatch(job_id):
            raise JobValidationError("job_id must be a UUID")
        try:
            job_id = str(UUID(job_id))
        except ValueError as exc:
            raise JobValidationError("job_id must be a valid UUID") from exc

        boot_method = payload.get("boot_method", "iso")
        if not isinstance(boot_method, str) or boot_method not in {"iso", "pxe"}:
            raise JobValidationError("boot_method must be iso or pxe")
        coordinator_address = payload.get("coordinator_address")
        coordinator_port = payload.get("coordinator_port")
        if coordinator_address is not None or coordinator_port is not None:
            if not isinstance(coordinator_address, str):
                raise JobValidationError("coordinator_address must be an IPv4 address")
            try:
                coordinator_ip = ipaddress.ip_address(coordinator_address)
            except ValueError as exc:
                raise JobValidationError("coordinator_address must be an IPv4 address") from exc
            if (coordinator_ip.version != 4 or coordinator_ip.is_unspecified
                    or coordinator_ip.is_loopback or coordinator_ip.is_multicast):
                raise JobValidationError("coordinator_address must be a usable unicast IPv4 address")
            if (isinstance(coordinator_port, bool) or not isinstance(coordinator_port, int)
                    or not 1024 <= coordinator_port <= 65535):
                raise JobValidationError("coordinator_port must be between 1024 and 65535")
        admission_mode = payload.get("admission_mode")
        max_clients = payload.get("max_clients")
        max_duration_seconds = payload.get("max_duration_seconds")
        source_size_bytes = payload.get("source_size_bytes")
        logical_sector_size = payload.get("logical_sector_size")
        confirm_destructive = payload.get("confirm_destructive", False)
        if not isinstance(confirm_destructive, bool):
            raise JobValidationError("confirm_destructive must be a boolean")
        if boot_method == "pxe":
            if confirm_destructive is not True:
                raise JobValidationError("PXE jobs require explicit confirm_destructive=true")
            if admission_mode not in {"interactive", "unattended"}:
                raise JobValidationError("PXE jobs require admission_mode interactive or unattended")
            for value, label in ((max_clients, "max_clients"), (max_duration_seconds, "max_duration_seconds")):
                if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1
                        or (label == "max_clients" and value > 4096)
                        or (label == "max_duration_seconds" and value > 604800)):
                    raise JobValidationError(f"{label} must be a positive integer or null")
            if max_clients is None and max_duration_seconds is None:
                raise JobValidationError("PXE admission requires a client limit, a time limit, or both")
            if admission_mode == "unattended" and (source_size_bytes is not None or logical_sector_size is not None):
                if (isinstance(source_size_bytes, bool) or not isinstance(source_size_bytes, int) or source_size_bytes <= 0
                        or isinstance(logical_sector_size, bool) or logical_sector_size not in {512, 4096}):
                    raise JobValidationError("unattended PXE source geometry must contain a positive size and supported logical sector size")
            elif admission_mode != "unattended" and (source_size_bytes is not None or logical_sector_size is not None):
                raise JobValidationError("source geometry is valid only for unattended PXE jobs")
            expected_policy = "automatic" if admission_mode == "unattended" else "manual"
            if payload.get("start_policy") != expected_policy:
                raise JobValidationError(f"PXE {admission_mode} admission requires start_policy={expected_policy}")
        elif (admission_mode is not None or max_clients is not None or max_duration_seconds is not None
                or source_size_bytes is not None or logical_sector_size is not None):
            raise JobValidationError("PXE admission/source geometry settings are valid only for PXE jobs")

        operation = payload.get("operation")
        if not isinstance(operation, str) or operation not in {"save", "restore", "clone"}:
            raise JobValidationError("operation must be 'save', 'restore', or 'clone'")
        if boot_method == "pxe" and operation != "restore":
            raise JobValidationError("PXE deployment jobs support restore operations only")

        image_id = payload.get("image_id")
        if operation == "clone":
            if image_id is not None:
                raise JobValidationError("clone jobs must not reference an image_id")
        elif not isinstance(image_id, str) or not _IMAGE_ID_RE.fullmatch(image_id):
            raise JobValidationError("image_id must be a simple identifier, not a path")

        repository_id = payload.get("repository_id")
        if repository_id is not None:
            if (operation not in {"restore", "save"} or not isinstance(repository_id, str)
                    or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", repository_id)):
                raise JobValidationError("repository_id is valid only for save or restore jobs and must be a simple repository ID")
        image_url = payload.get("image_url")
        if image_url is not None:
            if operation != "restore" or repository_id is not None:
                raise JobValidationError("image_url is a coordinator-side restore source and cannot be combined with repository_id")
            if (not isinstance(image_url, str) or not 1 <= len(image_url) <= 4096
                    or any(ord(char) < 0x21 for char in image_url)):
                raise JobValidationError("image_url must be a valid HTTP(S) manifest URL")
            try:
                parsed_image_url = urlsplit(image_url)
            except ValueError as exc:
                raise JobValidationError("image_url must be a valid HTTP(S) manifest URL") from exc
            if (parsed_image_url.scheme not in {"http", "https"} or not parsed_image_url.hostname
                    or parsed_image_url.username is not None or parsed_image_url.password is not None
                    or parsed_image_url.query or parsed_image_url.fragment):
                raise JobValidationError("image_url must be a valid HTTP(S) manifest URL")
        source_device = payload.get("source_device")
        if operation == "clone":
            if (not isinstance(source_device, str)
                    or not re.fullmatch(r"/dev/[A-Za-z0-9_.!/+:-]{1,120}", source_device)
                    or ".." in source_device.split("/") or "//" in source_device
                    or any(ord(char) < 32 for char in source_device)
                    or os.path.normpath(source_device) != source_device):
                raise JobValidationError("clone source_device must be a normalized absolute /dev path")
        elif source_device is not None:
            raise JobValidationError("source_device is only valid for clone jobs")
        post_action = payload.get("post_action", "none")
        if not isinstance(post_action, str) or post_action not in {"none", "reboot", "poweroff"}:
            raise JobValidationError("post_action must be none, reboot, or poweroff")
        if operation == "save" and post_action != "none":
            raise JobValidationError("post_action is supported only for restore and clone jobs")

        target_type = payload.get("target_type", "disk")
        if not isinstance(target_type, str) or target_type not in {"disk", "partition", "logical_volume"}:
            raise JobValidationError("target_type must be disk, partition or logical_volume")
        if boot_method == "pxe" and admission_mode == "unattended" and target_type != "disk":
            raise JobValidationError("unattended PXE automatic target selection supports whole disks only")
        if target_type == "logical_volume" and operation not in {"save", "restore"}:
            raise JobValidationError("logical_volume target_type is valid only for save or restore jobs")
        if operation == "save" and target_type not in {"disk", "logical_volume"}:
            raise JobValidationError("network save currently supports whole disks or logical volumes only")
        if operation == "clone" and target_type not in {"disk", "partition"}:
            raise JobValidationError("remote clone supports whole disks or partitions only")

        clients = payload.get("authorized_clients")
        if not isinstance(clients, list) or (not clients and boot_method != "pxe"):
            raise JobValidationError("authorized_clients must be a non-empty list for non-PXE jobs; PXE jobs use dynamic admission")
        normalized_clients: list[str] = []
        for mac in clients:
            if not isinstance(mac, str) or not _MAC_RE.fullmatch(mac):
                raise JobValidationError(f"Invalid client MAC address: {mac!r}")
            normalized = mac.lower()
            first_octet = int(normalized.split(":", 1)[0], 16)
            if first_octet & 1 or normalized == "00:00:00:00:00:00":
                raise JobValidationError(f"Client MAC must be a unicast hardware address: {mac!r}")
            if normalized in normalized_clients:
                raise JobValidationError(f"Duplicate authorized client: {normalized}")
            normalized_clients.append(normalized)

        raw_bindings = payload.get("target_bindings", {})
        if not isinstance(raw_bindings, dict) or len(raw_bindings) > len(normalized_clients):
            raise JobValidationError("target_bindings must map selected Client MACs to stable disk or partition identities")
        bindings: list[tuple[str, str | None, str | None, str | None]] = []
        seen_binding_macs: set[str] = set()
        for raw_mac, selector in raw_bindings.items():
            if not isinstance(raw_mac, str) or not _MAC_RE.fullmatch(raw_mac):
                raise JobValidationError("target_bindings contains an invalid Client MAC")
            mac = raw_mac.lower()
            if mac not in normalized_clients or mac in seen_binding_macs:
                raise JobValidationError("target_bindings may reference each selected Client only once")
            if (not isinstance(selector, dict)
                    or set(selector) not in ({"wwn", "serial"}, {"wwn", "serial", "partuuid"})):
                raise JobValidationError("each target binding must contain wwn and serial, plus partuuid for partition targets")
            wwn, serial = selector["wwn"], selector["serial"]
            partuuid = selector.get("partuuid")
            if target_type == "disk" and (wwn is None and serial is None):
                raise JobValidationError("whole-disk target bindings require WWN and/or serial")
            if target_type == "disk" and partuuid is not None:
                raise JobValidationError("whole-disk target bindings must not include partuuid")
            if target_type == "partition" and (partuuid is None or (wwn is None and serial is None)):
                raise JobValidationError("partition bindings require PARTUUID and parent-disk WWN and/or serial")
            if target_type not in {"disk", "partition"}:
                raise JobValidationError("stable target bindings are supported only for disk and partition restores")
            for value, label in ((wwn, "WWN"), (serial, "serial"), (partuuid, "PARTUUID")):
                if value is not None and (
                    not isinstance(value, str) or not value or len(value) > 256
                    or value != value.strip() or any(ord(char) < 32 for char in value)
                ):
                    raise JobValidationError(f"target binding {label} must be non-empty text without control characters")
            bindings.append((mac, wwn, serial, partuuid))
            seen_binding_macs.add(mac)

        if bindings and seen_binding_macs != set(normalized_clients):
            raise JobValidationError("stable target bindings must cover every selected Client in the job")
        if bindings and (operation != "restore" or target_type not in {"disk", "partition"}):
            raise JobValidationError("stable target bindings require disk or partition restore jobs")

        if operation == "save" and len(normalized_clients) != 1:
            raise JobValidationError("unicast save jobs require exactly one Client")

        interface = payload.get("network_interface")
        if boot_method == "pxe":
            if operation != "restore":
                raise JobValidationError("PXE boot currently requires an image restore")
            if interface != "auto":
                raise JobValidationError("PXE boot jobs must use network_interface=auto; the Live client already has DHCP networking")
            if repository_id is None and image_url is None:
                raise JobValidationError("PXE boot restore jobs require repository_id or a coordinator-side image_url")
            if bindings or normalized_clients:
                raise JobValidationError("PXE jobs must not contain MAC allowlists or per-client target bindings")
        elif not isinstance(interface, str) or not _INTERFACE_RE.fullmatch(interface):
            raise JobValidationError("network_interface must be a valid Linux interface name")

        transport = payload.get("transport")
        if transport not in {"unicast", "multicast", "auto"}:
            raise JobValidationError("transport must be unicast, multicast or auto")
        if transport == "auto" and operation != "restore":
            raise JobValidationError("automatic transport is supported for remote restore jobs only")
        multicast_group = payload.get("multicast_group")
        multicast_port = payload.get("multicast_port")
        if transport in {"multicast", "auto"}:
            if operation != "restore":
                raise JobValidationError("multicast/automatic transport is supported for remote restore jobs only")
            if not isinstance(multicast_group, str):
                raise JobValidationError("multicast_group must be an IPv4 address in 239.0.0.0/8")
            try:
                group_address = ipaddress.ip_address(multicast_group)
            except ValueError as exc:
                raise JobValidationError("multicast_group must be an IPv4 address in 239.0.0.0/8") from exc
            if group_address.version != 4 or group_address not in ipaddress.ip_network("239.0.0.0/8"):
                raise JobValidationError("multicast_group must be in administratively scoped 239.0.0.0/8")
            if (isinstance(multicast_port, bool) or not isinstance(multicast_port, int)
                    or not 1024 <= multicast_port <= 65534 or multicast_port % 2):
                raise JobValidationError("multicast_port must be an even UDPcast portbase between 1024 and 65534")
        elif multicast_group is not None or multicast_port is not None:
            raise JobValidationError("multicast_group/port are only valid for multicast transport or automatic transport")

        policy = payload.get("start_policy")
        if not isinstance(policy, str) or policy not in {"manual", "expected_clients", "deadline", "automatic"}:
            raise JobValidationError("start_policy must be manual, expected_clients, deadline, or automatic")
        if boot_method == "pxe" and policy != ("automatic" if admission_mode == "unattended" else "manual"):
            raise JobValidationError("PXE start_policy must match its interactive or unattended admission mode")
        if boot_method == "pxe" and policy in {"expected_clients", "deadline"}:
            raise JobValidationError("PXE admission uses max_clients and max_duration_seconds, not legacy start thresholds")
        if policy == "automatic":
            if (operation != "restore" or confirm_destructive is not True
                    or repository_id is None or (boot_method != "pxe" and not bindings)):
                raise JobValidationError(
                    "automatic unattended restores require explicit destructive confirmation "
                    "and a managed repository; non-PXE jobs also require stable target bindings"
                )

        expected = payload.get("expected_clients")
        deadline = payload.get("start_deadline")
        if policy == "expected_clients":
            if isinstance(expected, bool) or not isinstance(expected, int) or not 1 <= expected <= len(normalized_clients):
                raise JobValidationError("expected_clients must be between 1 and the authorized client count")
            if deadline is not None:
                raise JobValidationError("start_deadline is only valid with deadline policy")
        elif policy == "deadline":
            if not isinstance(deadline, str):
                raise JobValidationError("start_deadline is required for deadline policy")
            try:
                parsed = datetime.fromisoformat(deadline.replace("Z", "+00:00"))
            except ValueError as exc:
                raise JobValidationError("start_deadline must be an ISO-8601 timestamp") from exc
            if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
                raise JobValidationError("start_deadline must include a UTC timezone")
            if expected is not None:
                raise JobValidationError("expected_clients is only valid with expected_clients policy")
            deadline = parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        elif expected is not None or deadline is not None:
            raise JobValidationError("expected_clients/deadline conflict with manual start policy")

        return cls(
            job_id=job_id,
            operation=operation,
            image_id=image_id,
            authorized_clients=tuple(normalized_clients),
            network_interface=interface,
            transport=transport,
            multicast_group=multicast_group,
            multicast_port=multicast_port,
            start_policy=policy,
            expected_clients=expected,
            start_deadline=deadline,
            target_type=target_type,
            source_device=source_device,
            repository_id=repository_id,
            image_url=image_url,
            target_bindings=tuple(sorted(bindings)),
            post_action=post_action,
            boot_method=boot_method,
            confirm_destructive=confirm_destructive,
            coordinator_address=coordinator_address,
            coordinator_port=coordinator_port,
            admission_mode=admission_mode,
            max_clients=max_clients,
            max_duration_seconds=max_duration_seconds,
            source_size_bytes=source_size_bytes,
            logical_sector_size=logical_sector_size,
        )

    @classmethod
    def from_json(cls, document: str) -> "DeploymentJob":
        try:
            payload = json.loads(
                document, object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant, parse_float=_parse_finite_json_float,
            )
        except (TypeError, json.JSONDecodeError) as exc:
            raise JobValidationError("Job document is not valid JSON") from exc
        return cls.from_dict(payload)

    def to_dict(self) -> dict[str, Any]:
        """Return the canonical schema-v2 representation."""
        document = {
            "schema_version": self.schema_version,
            "job_id": self.job_id,
            "operation": self.operation,
            "image_id": self.image_id,
            "target_type": self.target_type,
            "authorized_clients": list(self.authorized_clients),
            "network_interface": self.network_interface,
            "transport": self.transport,
            "start_policy": self.start_policy,
            "expected_clients": self.expected_clients,
            "start_deadline": self.start_deadline,
        }
        if self.multicast_group is not None:
            document["multicast_group"] = self.multicast_group
        if self.multicast_port is not None:
            document["multicast_port"] = self.multicast_port
        if self.source_device is not None:
            document["source_device"] = self.source_device
        if self.repository_id is not None:
            document["repository_id"] = self.repository_id
        if self.image_url is not None:
            document["image_url"] = self.image_url
        if self.post_action != "none":
            document["post_action"] = self.post_action
        if self.boot_method != "iso":
            document["boot_method"] = self.boot_method
        if self.confirm_destructive:
            document["confirm_destructive"] = True
        if self.coordinator_address is not None:
            document["coordinator_address"] = self.coordinator_address
            document["coordinator_port"] = self.coordinator_port
        if self.admission_mode is not None:
            document["admission_mode"] = self.admission_mode
            document["max_clients"] = self.max_clients
            document["max_duration_seconds"] = self.max_duration_seconds
            if self.source_size_bytes is not None:
                document["source_size_bytes"] = self.source_size_bytes
                document["logical_sector_size"] = self.logical_sector_size
        if self.target_bindings:
            document["target_bindings"] = {
                mac: (
                    {"wwn": wwn, "serial": serial, "partuuid": partuuid}
                    if partuuid is not None else {"wwn": wwn, "serial": serial}
                )
                for mac, wwn, serial, partuuid in self.target_bindings
            }
        return document

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    def authorizes_client(self, mac_address: str) -> bool:
        """Check membership only; this is not cryptographic authentication."""
        if not isinstance(mac_address, str) or not _MAC_RE.fullmatch(mac_address):
            return False
        first_octet = int(mac_address.split(":", 1)[0], 16)
        if first_octet & 1 or mac_address.lower() == "00:00:00:00:00:00":
            return False
        if self.boot_method == "pxe":
            return True
        return mac_address.lower() in self.authorized_clients

    def authorizes_target(self, mac_address: str, device: dict[str, Any]) -> bool:
        """Enforce an optional per-Client physical target binding.

        Jobs without a binding retain interactive target approval. A configured
        binding requires every supplied hardware identifier to match; transient
        /dev names are never used as identity.
        """
        if not isinstance(mac_address, str) or not self.authorizes_client(mac_address):
            return False
        selector = next(
            ((wwn, serial, partuuid) for mac, wwn, serial, partuuid in self.target_bindings
             if mac == mac_address.lower()),
            None,
        )
        if selector is None:
            return True
        if not isinstance(device, dict):
            return False
        wwn, serial, partuuid = selector
        if wwn is not None:
            actual_wwn = device.get("wwn")
            if not isinstance(actual_wwn, str) or actual_wwn.strip().lower() != wwn.lower():
                return False
        if serial is not None:
            actual_serial = device.get("serial")
            if not isinstance(actual_serial, str) or actual_serial.strip() != serial:
                return False
        if partuuid is not None:
            actual_partuuid = device.get("partuuid")
            if not isinstance(actual_partuuid, str) or actual_partuuid.strip().lower() != partuuid.lower():
                return False
        return True
