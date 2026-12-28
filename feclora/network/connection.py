"""Plain TCP connection helpers for the trusted deployment network.

Feclora deliberately does not provide transport encryption or peer certificates.
Use these bounded helpers only on an isolated deployment network.
"""
from __future__ import annotations

import math
import re
import socket
import subprocess
import time
from typing import Callable

from .remote_clone_protocol import RemoteCloneCancelled


def connect_tcp(
    host: str,
    port: int,
    *,
    timeout: float = 15.0,
    io_timeout: float = 120.0,
    cancel_check: Callable[[], bool] | None = None,
    connect_poll_interval: float = 0.25,
    source_address: str | None = None,
    network_interface: str | None = None,
) -> socket.socket:
    """Connect over TCP, optionally enforcing a selected local interface."""
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not 0 < timeout <= 3600 or not math.isfinite(timeout)):
        raise ValueError("connection timeout must be finite, positive and at most one hour")
    if (isinstance(io_timeout, bool) or not isinstance(io_timeout, (int, float))
            or not 0 < io_timeout <= 86400 or not math.isfinite(io_timeout)):
        raise ValueError("TCP I/O timeout must be finite, positive and at most 24 hours")
    if (isinstance(connect_poll_interval, bool)
            or not isinstance(connect_poll_interval, (int, float))
            or not 0.05 <= connect_poll_interval <= 5.0
            or not math.isfinite(connect_poll_interval)):
        raise ValueError("connection polling interval must be finite and between 0.05 and 5 seconds")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Server TCP port must be an integer between 1 and 65535")
    parsed_source = None
    if source_address is not None:
        try:
            socket.inet_pton(socket.AF_INET, source_address)
            parsed_source = source_address
        except OSError as exc:
            raise ValueError("source_address must be a valid IPv4 address") from exc
    if network_interface is not None and (
        not isinstance(network_interface, str)
        or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,15}", network_interface)
        or source_address is None
    ):
        raise ValueError("network_interface requires a valid selected interface and source_address")
    deadline = time.monotonic() + timeout
    connect_host = host
    while True:
        if cancel_check is not None and cancel_check():
            raise RemoteCloneCancelled("operation cancelled while connecting to Server")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise socket.timeout("timed out connecting to Server")
        if network_interface is not None:
            try:
                destinations = sorted({item[4][0] for item in socket.getaddrinfo(
                    host, port, socket.AF_INET, socket.SOCK_STREAM
                )})
                if not destinations:
                    raise OSError("Server hostname has no IPv4 addresses")
                connect_host = destinations[0]
                for destination in destinations:
                    route = subprocess.run(
                        ["/usr/sbin/ip", "-4", "route", "get", destination,
                         "from", source_address],
                        stdin=subprocess.DEVNULL, capture_output=True, text=True,
                        check=False, timeout=3,
                    )
                    if route.returncode != 0:
                        raise OSError("cannot resolve route through selected Client interface")
                    fields = route.stdout.split()
                    if ("dev" not in fields or fields[fields.index("dev") + 1] != network_interface
                            or "src" not in fields or fields[fields.index("src") + 1] != source_address):
                        raise OSError(
                            f"kernel route to {destination} does not use selected interface "
                            f"{network_interface} and source address {source_address}"
                        )
            except (OSError, subprocess.SubprocessError, IndexError) as exc:
                raise OSError(f"selected Client network route is unavailable: {exc}") from exc
        try:
            connection = socket.create_connection(
                (connect_host, port), timeout=min(float(connect_poll_interval), remaining),
                source_address=(parsed_source, 0) if parsed_source is not None else None,
            )
            connection.settimeout(io_timeout)
            return connection
        except socket.timeout:
            continue


def accept_tcp(accepted_socket: socket.socket, *, io_timeout: float = 120.0) -> socket.socket:
    """Set a bounded I/O timeout on an accepted plain TCP connection."""
    if (isinstance(io_timeout, bool) or not isinstance(io_timeout, (int, float))
            or not 0 < io_timeout <= 86400 or not math.isfinite(io_timeout)):
        raise ValueError("TCP I/O timeout must be finite, positive and at most 24 hours")
    accepted_socket.settimeout(io_timeout)
    return accepted_socket
