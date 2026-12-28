"""Parse identity-free PXE answer handoff parameters from the Live kernel command line.

The answer URL and job UUID are public locators. This deployment explicitly
trusts the configured PXE HTTP server to supply the intended answer; the Live
client still validates the downloaded JSON schema before using its fields.
"""
from __future__ import annotations

import ipaddress
import shlex
import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit


class PXEBootRequestError(ValueError):
    """PXE kernel handoff parameters are missing, duplicated or invalid."""


@dataclass(frozen=True)
class PXEBootRequest:
    mode: str
    job_id: str | None = None
    server_address: str | None = None
    http_port: int | None = None
    answer_url: str | None = None
    client_mac: str | None = None
    coordinator_port: int | None = None


def _answer_endpoint(value: str, job_id: str) -> tuple[str, int]:
    try:
        parsed = urlsplit(value)
        port = parsed.port
        address = ipaddress.ip_address(parsed.hostname or "")
    except ValueError as exc:
        raise PXEBootRequestError("PXE answer URL must contain a valid IPv4 listener and port") from exc
    if (parsed.scheme != "http" or address.version != 4 or address.is_unspecified
            or address.is_loopback or address.is_multicast or port is None or not 1 <= port <= 65535
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise PXEBootRequestError("PXE answer URL must be plain HTTP to a usable unicast IPv4 listener")
    if parsed.path != f"/answers/{job_id}/answer.json":
        raise PXEBootRequestError("PXE answer URL path must identify this job's answer.json")
    return str(address), port


def parse_dhcp_answer_url(value: str) -> PXEBootRequest:
    """Validate the stable, DHCP-advertised Caddy answer locator."""
    try:
        parsed = urlsplit(value)
        port = parsed.port
        address = ipaddress.ip_address(parsed.hostname or "")
    except ValueError as exc:
        raise PXEBootRequestError("DHCP answer URL must contain a valid IPv4 listener and port") from exc
    if (parsed.scheme != "http" or address.version != 4 or address.is_unspecified
            or address.is_loopback or address.is_multicast or port is None or not 1 <= port <= 65535
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.path != "/unattended-answer.json"):
        raise PXEBootRequestError(
            "DHCP answer URL must be plain HTTP to a usable IPv4 listener at /unattended-answer.json"
        )
    return PXEBootRequest(
        mode="unattended-answer", server_address=str(address),
        http_port=port, answer_url=value,
    )


def parse_pxe_boot_request(command_line: str) -> PXEBootRequest:
    if not isinstance(command_line, str) or len(command_line) > 65536:
        raise PXEBootRequestError("kernel command line must be text under 64 KiB")
    try:
        arguments = shlex.split(command_line, posix=True)
    except ValueError as exc:
        raise PXEBootRequestError("kernel command line contains invalid quoting") from exc
    keys = {
        "feclora.pxe_mode", "feclora.pxe_job_id", "feclora.pxe_answer_url",
        "feclora.unattended_url", "feclora.pxe_client_mac",
        "feclora.pxe_coordinator_address", "feclora.pxe_coordinator_port",
    }
    values: dict[str, str] = {}
    for argument in arguments:
        if "=" not in argument:
            continue
        key, value = argument.split("=", 1)
        if key not in keys:
            continue
        if key in values:
            raise PXEBootRequestError(f"duplicate PXE handoff parameter: {key}")
        if not value or any(ord(char) < 33 or ord(char) > 126 for char in value):
            raise PXEBootRequestError(f"invalid PXE handoff value: {key}")
        values[key] = value

    client_mac = values.get("feclora.pxe_client_mac")
    if client_mac is not None:
        import re
        if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", client_mac):
            raise PXEBootRequestError("PXE client MAC parameter is invalid")
        client_mac = client_mac.lower()

    # ISO and PXE boots use the same Live service and answer contract. The ISO
    # needs only the public Caddy URL; PXE keeps its existing explicit job
    # handoff for compatibility with the admission/boot-script flow.
    if "feclora.unattended_url" in values:
        if len(values) != 1:
            raise PXEBootRequestError("generic unattended URL must not be combined with PXE handoff parameters")
        answer_url = values["feclora.unattended_url"]
        parsed = urlsplit(answer_url)
        parts = parsed.path.split("/")
        if len(parts) != 4 or parts[1] != "answers" or parts[3] != "answer.json":
            raise PXEBootRequestError("unattended URL path must identify /answers/<job-uuid>/answer.json")
        job_id = parts[2]
        try:
            canonical = str(uuid.UUID(job_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise PXEBootRequestError("unattended answer URL must contain a canonical job UUID") from exc
        if canonical != job_id:
            raise PXEBootRequestError("unattended answer URL job ID must use canonical UUID notation")
        address, port = _answer_endpoint(answer_url, job_id)
        return PXEBootRequest(
            mode="unattended-answer", job_id=job_id, server_address=address,
            http_port=port, answer_url=answer_url, client_mac=client_mac,
        )

    mode = values.get("feclora.pxe_mode", "interactive")
    if mode == "interactive":
        if "feclora.pxe_answer_url" in values:
            raise PXEBootRequestError("interactive PXE boot must not carry unattended answer parameters")
        interactive_fields = {
            "feclora.pxe_job_id", "feclora.pxe_coordinator_address",
            "feclora.pxe_coordinator_port", "feclora.pxe_client_mac",
        }
        if not interactive_fields.intersection(values):
            if any(key in values for key in keys - {"feclora.pxe_mode"}):
                raise PXEBootRequestError("interactive PXE boot must not carry unattended answer parameters")
            return PXEBootRequest(mode="interactive")
        if set(values) != {"feclora.pxe_mode", *interactive_fields}:
            raise PXEBootRequestError("interactive PXE job handoff requires job ID, coordinator endpoint and client MAC")
        job_id = values["feclora.pxe_job_id"]
        try:
            canonical = str(uuid.UUID(job_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise PXEBootRequestError("interactive PXE job ID must be a UUID") from exc
        if canonical != job_id:
            raise PXEBootRequestError("interactive PXE job ID must use canonical UUID notation")
        try:
            address = ipaddress.ip_address(values["feclora.pxe_coordinator_address"])
            port = int(values["feclora.pxe_coordinator_port"])
        except (ValueError, TypeError) as exc:
            raise PXEBootRequestError("interactive PXE coordinator endpoint is invalid") from exc
        if (address.version != 4 or address.is_unspecified or address.is_loopback
                or address.is_multicast or not 1024 <= port <= 65535
                or str(port) != values["feclora.pxe_coordinator_port"]):
            raise PXEBootRequestError("interactive PXE coordinator endpoint is invalid")
        return PXEBootRequest(
            mode="interactive", job_id=job_id, server_address=str(address),
            coordinator_port=port, client_mac=client_mac,
        )
    if mode != "unattended-answer":
        raise PXEBootRequestError("PXE mode must be interactive or unattended-answer")
    required = {"feclora.pxe_mode", "feclora.pxe_job_id", "feclora.pxe_answer_url"}
    if not required.issubset(values) or set(values) - required - {"feclora.pxe_client_mac"}:
        raise PXEBootRequestError("unattended answer PXE boot requires job ID and answer URL")
    job_id = values["feclora.pxe_job_id"]
    try:
        canonical = str(uuid.UUID(job_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise PXEBootRequestError("unattended PXE job ID must be a UUID") from exc
    if canonical != job_id:
        raise PXEBootRequestError("unattended PXE job ID must use canonical UUID notation")
    address, port = _answer_endpoint(values["feclora.pxe_answer_url"], job_id)
    return PXEBootRequest(
        mode="unattended-answer", job_id=job_id, server_address=address,
        http_port=port, answer_url=values["feclora.pxe_answer_url"],
        client_mac=client_mac,
    )
