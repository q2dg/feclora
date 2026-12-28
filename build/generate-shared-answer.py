#!/usr/bin/env python3
"""Generate one canonical schema-v2 shared unattended restore answer."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from feclora.deployment.job import DeploymentJob, JobValidationError
from feclora.deployment.job_builder import multicast_network_settings


class AnswerGenerationError(ValueError):
    """The shared deployment answer cannot be generated safely."""


def _parse_binding(value: str, target_type: str) -> tuple[str, dict[str, str | None]]:
    if "=" not in value:
        raise AnswerGenerationError("each --client must use MAC=WWN|SERIAL|PARTUUID")
    mac, selectors = value.split("=", 1)
    fields = selectors.split("|")
    if len(fields) not in {2, 3}:
        raise AnswerGenerationError("each --client must use MAC=WWN|SERIAL|PARTUUID")
    wwn, serial = fields[0], fields[1]
    partuuid = fields[2] if len(fields) == 3 else ""
    if target_type == "partition" and not partuuid:
        raise AnswerGenerationError("partition targets require PARTUUID and parent WWN and/or serial")
    if not wwn and not serial:
        raise AnswerGenerationError("each Client requires a WWN, serial, or both for the parent disk")
    if target_type == "disk" and partuuid:
        raise AnswerGenerationError("whole-disk bindings must not include PARTUUID")
    return mac, {"wwn": wwn or None, "serial": serial or None, "partuuid": partuuid or None}

def build_shared_answer(
    *,
    image_id: str,
    repository_id: str,
    clients: list[str] | None = None,
    network_interface: str = "auto",
    boot_method: str = "iso",
    target_type: str = "disk",
    transport: str = "unicast",
    max_clients: int | None = None,
    max_duration_seconds: int | None = None,
    source_size_bytes: int | None = None,
    logical_sector_size: int | None = None,
    job_id: str | None = None,
) -> str:
    """Build the shared unattended answer; PXE clients are admitted dynamically."""
    macs: list[str] = []
    bindings: dict[str, dict[str, str | None]] = {}
    if boot_method == "pxe":
        if target_type != "disk":
            raise AnswerGenerationError("unattended PXE restore automatically selects one compatible internal whole disk")
        if clients:
            raise AnswerGenerationError("PXE answers do not accept a client MAC allowlist")
        if max_clients is None and max_duration_seconds is None:
            raise AnswerGenerationError("PXE admission requires a client limit, a time limit, or both")
        if (isinstance(source_size_bytes, bool) or not isinstance(source_size_bytes, int) or source_size_bytes <= 0
                or isinstance(logical_sector_size, bool) or logical_sector_size not in {512, 4096}):
            raise AnswerGenerationError("PXE answer requires source size and logical sector size from the image manifest")
        admission_mode = "unattended"
        interface = "auto"
    else:
        for entry in clients or []:
            mac, binding = _parse_binding(entry, target_type)
            macs.append(mac)
            bindings[mac] = binding
        admission_mode = None
        interface = network_interface
    payload = {
        "schema_version": 2,
        "job_id": job_id or str(uuid4()),
        "operation": "restore",
        "image_id": image_id,
        "target_type": target_type,
        "authorized_clients": macs,
        "network_interface": interface,
        "boot_method": boot_method,
        "transport": transport,
        "start_policy": "automatic",
        "repository_id": repository_id,
        "confirm_destructive": True,
    }
    if admission_mode is not None:
        payload.update({
            "admission_mode": admission_mode,
            "max_clients": max_clients,
            "max_duration_seconds": max_duration_seconds,
            "source_size_bytes": source_size_bytes,
            "logical_sector_size": logical_sector_size,
        })
    if bindings:
        payload["target_bindings"] = bindings
    if transport in {"multicast", "auto"}:
        payload.update(multicast_network_settings(payload["job_id"]))
    try:
        job = DeploymentJob.from_dict(payload)
    except JobValidationError as exc:
        raise AnswerGenerationError(str(exc)) from exc
    answer = job.to_dict()
    return json.dumps(answer, sort_keys=True, separators=(",", ":")) + "\n"


def write_shared_answer(document: str, output: str) -> None:
    """Create the answer atomically without replacing an existing file."""
    destination = Path(output)
    if not destination.is_absolute() or not destination.parent.is_dir() or destination.parent.is_symlink():
        raise AnswerGenerationError("output must be an absolute path in an existing real directory")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(destination, flags, 0o600)
    except FileExistsError as exc:
        raise AnswerGenerationError("output already exists; refusing to overwrite") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(document)
            stream.flush()
            os.fsync(stream.fileno())
        directory_fd = os.open(destination.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except Exception:
        try:
            destination.unlink()
        except OSError:
            pass
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--repository-id", required=True)
    parser.add_argument("--client", action="append", default=None,
                        help="ISO/USB cohort only: repeat MAC=WWN|SERIAL|PARTUUID")
    parser.add_argument("--max-clients", type=int,
                        help="PXE admission cap; optional when a time limit is set")
    parser.add_argument("--max-duration-seconds", type=int,
                        help="PXE admission window in seconds; optional when a client cap is set")
    parser.add_argument("--source-size-bytes", type=int,
                        help="PXE image source size from its manifest")
    parser.add_argument("--logical-sector-size", type=int, choices=(512, 4096),
                        help="PXE image logical sector size from its manifest")
    parser.add_argument("--network-interface", default="enp2s0",
                        help="Server/Live interface for ISO or USB boot (default: enp2s0)")
    parser.add_argument("--boot-method", choices=("iso", "pxe"), default="iso")
    parser.add_argument("--target-type", choices=("disk", "partition"), default="disk")
    parser.add_argument("--transport", choices=("auto", "unicast", "multicast"), default="unicast")
    parser.add_argument("--output", required=True, help="new shared answer JSON path; never overwritten")
    args = parser.parse_args()
    try:
        document = build_shared_answer(
            image_id=args.image_id, repository_id=args.repository_id,
            clients=args.client, network_interface=args.network_interface,
            boot_method=args.boot_method, target_type=args.target_type,
            transport=args.transport,
            max_clients=args.max_clients, max_duration_seconds=args.max_duration_seconds,
            source_size_bytes=args.source_size_bytes, logical_sector_size=args.logical_sector_size,
        )
        write_shared_answer(document, args.output)
    except (AnswerGenerationError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    job = json.loads(document)
    print(json.dumps({
        "output": args.output, "job_id": job["job_id"],
        "admission_mode": job.get("admission_mode", "cohort"),
        "max_clients": job.get("max_clients"),
        "max_duration_seconds": job.get("max_duration_seconds"),
        "source_size_bytes": job.get("source_size_bytes"),
        "logical_sector_size": job.get("logical_sector_size"),
        "transport": job["transport"], "boot_method": args.boot_method,
    }, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
