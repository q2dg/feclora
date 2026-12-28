"""First-run plain-TCP Server deployment configuration bootstrap."""
from __future__ import annotations

import ipaddress
import json
import os
import stat
import tempfile
from typing import Any


class BootstrapError(RuntimeError):
    """Server deployment bootstrap failed safely."""


def _ensure_directory(path: str, mode: int = 0o700) -> str:
    os.makedirs(path, mode=mode, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != 0:
        raise BootstrapError(f"{path} must be a real root-owned directory")
    os.chmod(path, mode)
    return path


def _write_json(path: str, value: dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    fd, temporary = tempfile.mkstemp(prefix=".deployment-server.", dir=directory)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        dirfd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def ensure_server_deployment_config(
    bind_address: str,
    *,
    config_path: str = "/etc/feclora/deployment-server.json",
    repository: str = "/var/lib/feclora/images",
) -> bool:
    """Create the plain-TCP Server configuration and repository directories.

    Existing operator-managed configuration is never rewritten.
    """
    if os.geteuid() != 0:
        raise BootstrapError("Server deployment bootstrap requires root")
    try:
        address = ipaddress.ip_address(bind_address)
    except ValueError as exc:
        raise BootstrapError("Server bind address must be a concrete IPv4 address") from exc
    if address.version != 4 or address.is_unspecified or address.is_multicast:
        raise BootstrapError("Server bind address must be a concrete unicast IPv4 address")
    _ensure_directory(os.path.dirname(config_path), 0o700)
    if os.path.lexists(config_path):
        info = os.lstat(config_path)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise BootstrapError("existing Server deployment config must be root-owned mode 0600")
        return False
    _ensure_directory(repository, 0o700)
    config = {
        "schema_version": 2,
        "bind_address": str(address),
        "port": 9443,
        "repository": repository,
    }
    _write_json(config_path, config)
    return True
