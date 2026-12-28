"""Root-owned runtime configuration for plain-TCP deployment endpoints."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import stat
from dataclasses import dataclass
from typing import Any


class RuntimeConfigError(RuntimeError):
    """Deployment runtime configuration is missing, unsafe or malformed."""


_MAC = re.compile(r"^(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")


def _secure_file(path: Any, label: str) -> str:
    if not isinstance(path, str) or not os.path.isabs(path):
        raise RuntimeConfigError(f"{label} path must be absolute")
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise RuntimeConfigError(f"{label} is unavailable: {exc}") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0:
        raise RuntimeConfigError(f"{label} must be a root-owned regular file, not a symlink")
    if info.st_mode & 0o077:
        raise RuntimeConfigError(f"{label} must not be accessible by group or other users")
    return path


def _repository(path: Any) -> str:
    if not isinstance(path, str) or not os.path.isabs(path):
        raise RuntimeConfigError("image repository path must be absolute")
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise RuntimeConfigError(f"image repository is unavailable: {exc}") from exc
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise RuntimeConfigError("image repository must be a root-owned real directory and not group/other-writable")
    return path


def _read_config(path: str, expected_fields: set[str]) -> dict[str, Any]:
    _secure_file(path, "deployment configuration")
    try:
        if os.path.getsize(path) > 64 * 1024:
            raise RuntimeConfigError("deployment configuration exceeds 64 KiB")
        with open(path, "r", encoding="utf-8") as stream:
            value = json.load(stream, object_pairs_hook=_reject_duplicates)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeConfigError(f"cannot read deployment configuration: {exc}") from exc
    if (not isinstance(value, dict) or value.get("schema_version") != 2
            or isinstance(value.get("schema_version"), bool)):
        raise RuntimeConfigError("unsupported deployment configuration schema; recreate it without TLS fields")
    if set(value) != expected_fields:
        raise RuntimeConfigError("deployment configuration has missing or unknown fields")
    return value


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeConfigError(f"duplicate configuration field: {key}")
        result[key] = value
    return result


def _port(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1024 <= value <= 65535:
        raise RuntimeConfigError("deployment control port must be between 1024 and 65535")
    return value


def _mac(value: Any) -> str:
    if not isinstance(value, str) or not _MAC.fullmatch(value):
        raise RuntimeConfigError("client MAC address is invalid")
    normalized = value.lower()
    first = int(normalized.split(":", 1)[0], 16)
    if first & 1 or normalized == "00:00:00:00:00:00":
        raise RuntimeConfigError("client MAC must be a unicast hardware address")
    return normalized


@dataclass(frozen=True)
class ServerRuntimeConfig:
    bind_address: str
    port: int
    repository: str


def load_server_runtime_config(path: str) -> ServerRuntimeConfig:
    value = _read_config(path, {"schema_version", "bind_address", "port", "repository"})
    address = value["bind_address"]
    if not isinstance(address, str) or not address:
        raise RuntimeConfigError("bind_address must be a concrete interface address")
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError as exc:
        raise RuntimeConfigError("bind_address must be an IPv4 or IPv6 address") from exc
    if parsed.version != 4 or parsed.is_unspecified or parsed.is_multicast:
        raise RuntimeConfigError("bind_address must be a concrete unicast IPv4 address")
    return ServerRuntimeConfig(
        bind_address=address, port=_port(value["port"]),
        repository=_repository(value["repository"]),
    )


@dataclass(frozen=True)
class ClientRuntimeConfig:
    host: str
    port: int
    mac_address: str
    repository: str


def load_client_runtime_config(path: str) -> ClientRuntimeConfig:
    value = _read_config(path, {"schema_version", "host", "port", "mac_address", "repository"})
    host = value["host"]
    if not isinstance(host, str) or not host or len(host) > 253 or any(ord(c) < 33 for c in host):
        raise RuntimeConfigError("Server host must be a valid hostname or address")
    return ClientRuntimeConfig(
        host=host, port=_port(value["port"]), mac_address=_mac(value["mac_address"]),
        repository=_repository(value["repository"]),
    )
