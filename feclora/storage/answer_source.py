"""Temporary, read-only partition access for selecting a shared answer file."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import uuid
from pathlib import Path
from typing import Any

from feclora.storage.inventory import collect_inventory


class AnswerSourceError(RuntimeError):
    """A local answer-file source could not be safely accessed."""


ROOT = Path("/run/feclora-answer-source")
REGISTRY_PARENT = Path("/run/feclora/answer-source")
REGISTRY = REGISTRY_PARENT / "mounts"


def _private_directory(path: Path, *, mode: int = 0o700) -> None:
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    info = os.lstat(path)
    if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_uid != 0 or info.st_mode & 0o022):
        raise AnswerSourceError("answer-source runtime directory must be root-owned and not group/world writable")
    os.chmod(path, mode)


def _devices(items: Any):
    if not isinstance(items, list):
        return
    for item in items:
        if not isinstance(item, dict):
            continue
        yield item
        yield from _devices(item.get("children"))


def mount_answer_partition(device_path: str) -> dict[str, Any]:
    if not isinstance(device_path, str) or not device_path.startswith("/dev/") or os.path.normpath(device_path) != device_path:
        raise AnswerSourceError("selected device path is invalid")
    try:
        matches = [item for item in _devices(collect_inventory().get("devices"))
                   if item.get("type") == "part" and item.get("path") == device_path]
    except Exception as exc:
        raise AnswerSourceError(f"cannot verify selected partition: {exc}") from exc
    if len(matches) != 1:
        raise AnswerSourceError("selected device is not exactly one detected partition")
    device = matches[0]
    _private_directory(ROOT, mode=0o711)
    _private_directory(REGISTRY_PARENT)
    _private_directory(REGISTRY)
    mountpoints = [item for item in device.get("mountpoints", []) if isinstance(item, str) and item]
    owned = False
    if mountpoints:
        if len(mountpoints) != 1:
            raise AnswerSourceError("selected partition has multiple mountpoints; choose an unambiguous partition")
        mountpoint = Path(mountpoints[0])
        if not mountpoint.is_absolute():
            raise AnswerSourceError("existing partition mountpoint is not absolute")
        try:
            mount_info = os.lstat(mountpoint)
        except OSError as exc:
            raise AnswerSourceError("existing partition mountpoint is unavailable") from exc
        if stat.S_ISLNK(mount_info.st_mode) or not stat.S_ISDIR(mount_info.st_mode):
            raise AnswerSourceError("existing partition mountpoint is unavailable")
    else:
        mountpoint = ROOT / str(uuid.uuid4())
        mountpoint.mkdir(mode=0o755)
        try:
            subprocess.run(
                ["/usr/bin/mount", "-o", "ro,nosuid,nodev,noexec", "--", device_path, str(mountpoint)],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=15,
            )
            verified = subprocess.run(
                ["/usr/bin/findmnt", "-n", "-o", "SOURCE,OPTIONS", "--mountpoint", str(mountpoint)],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=5,
            )
            fields = verified.stdout.strip().split(None, 1)
            if len(fields) != 2 or os.path.realpath(fields[0]) != os.path.realpath(device_path):
                raise AnswerSourceError("mounted partition source does not match the selected device")
            options = set(fields[1].split(","))
            if not {"ro", "nosuid", "nodev", "noexec"}.issubset(options):
                raise AnswerSourceError("partition mount does not have the required read-only safety options")
            owned = True
        except (OSError, subprocess.SubprocessError, AnswerSourceError) as exc:
            try:
                subprocess.run(["/usr/bin/umount", str(mountpoint)], stdin=subprocess.DEVNULL,
                               capture_output=True, check=False, timeout=10)
            except (OSError, subprocess.SubprocessError):
                pass
            try:
                mountpoint.rmdir()
            except OSError:
                pass
            if isinstance(exc, AnswerSourceError):
                raise
            raise AnswerSourceError(f"cannot mount selected partition read-only: {exc}") from exc

    token = str(uuid.uuid4())
    record = {"token": token, "device": device_path, "mountpoint": str(mountpoint), "owned": owned}
    path = REGISTRY / f"{token}.json"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as exc:
        if owned:
            try:
                subprocess.run(["/usr/bin/umount", str(mountpoint)], stdin=subprocess.DEVNULL,
                               capture_output=True, check=False, timeout=10)
            except (OSError, subprocess.SubprocessError):
                pass
            try:
                mountpoint.rmdir()
            except OSError:
                pass
        raise AnswerSourceError(f"cannot register temporary answer-source mount: {exc}") from exc
    return {"mount_token": token, "mountpoint": str(mountpoint), "owned": owned}


def _record(token: str) -> dict[str, Any]:
    if not isinstance(token, str):
        raise AnswerSourceError("mount token is invalid")
    try:
        uuid.UUID(token)
        path = REGISTRY / f"{token}.json"
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077 or info.st_size > 2048:
            raise AnswerSourceError("answer-source mount registration is unsafe")
        value = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        raise AnswerSourceError("answer-source mount token is unknown or invalid") from exc
    if not isinstance(value, dict) or value.get("token") != token or not isinstance(value.get("mountpoint"), str):
        raise AnswerSourceError("answer-source mount registration is malformed")
    return value


def _verify_registered_mount(record: dict[str, Any]) -> None:
    try:
        result = subprocess.run(
            ["/usr/bin/findmnt", "-n", "-o", "SOURCE", "--mountpoint", record["mountpoint"]],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AnswerSourceError(f"registered answer-source partition is no longer mounted: {exc}") from exc
    source = result.stdout.strip().split("[", 1)[0]
    if not source or os.path.realpath(source) != os.path.realpath(record["device"]):
        raise AnswerSourceError("registered mountpoint no longer belongs to the selected partition")


def join_local_answer(source_path: str, mount_token: str) -> dict[str, Any]:
    record = _record(mount_token)
    mountpoint = Path(record["mountpoint"])
    try:
        candidate = Path(source_path)
        if not candidate.is_absolute():
            raise AnswerSourceError("selected answer file path must be absolute")
        resolved_root = mountpoint.resolve(strict=True)
        resolved = candidate.resolve(strict=True)
        if os.path.commonpath((str(resolved_root), str(resolved))) != str(resolved_root):
            raise AnswerSourceError("selected answer file is outside the mounted partition")
        _verify_registered_mount(record)
        info = os.lstat(candidate)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024:
            raise AnswerSourceError("selected answer must be a regular file no larger than 64 KiB")
        fd = os.open(resolved, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or opened.st_size > 64 * 1024:
                raise AnswerSourceError("selected answer file changed or exceeds 64 KiB")
            chunks = bytearray()
            while len(chunks) <= 64 * 1024:
                chunk = os.read(fd, 8192)
                if not chunk:
                    break
                chunks.extend(chunk)
            if len(chunks) > 64 * 1024:
                raise AnswerSourceError("selected answer file exceeds 64 KiB")
        finally:
            os.close(fd)
    except AnswerSourceError:
        raise
    except OSError as exc:
        raise AnswerSourceError(f"cannot safely read selected answer file: {exc}") from exc

    from feclora.network.pxe_answer import parse_pxe_answer, PXEAnswerError
    try:
        answer = parse_pxe_answer(bytes(chunks))
    except PXEAnswerError as exc:
        raise AnswerSourceError(f"selected file is not a valid shared DeploymentJob answer: {exc}") from exc
    if not answer.get("coordinator_address") or not answer.get("coordinator_port"):
        raise AnswerSourceError("shared answer has no embedded coordinator endpoint")
    try:
        from feclora.deployment.runtime_config import load_client_runtime_config
        client = load_client_runtime_config("/etc/feclora/deployment-client.json")
        mac = client.mac_address.lower()
    except Exception as exc:
        raise AnswerSourceError(f"cannot identify this Live Client: {exc}") from exc
    if answer.get("boot_method") == "pxe":
        if (answer.get("admission_mode") != "unattended"
                or answer.get("authorized_clients") != []
                or "target_bindings" in answer
                or answer.get("target_type") != "disk"
                or answer.get("source_size_bytes") is None
                or answer.get("logical_sector_size") not in {512, 4096}):
            raise AnswerSourceError("PXE answer lacks the dynamic-admission and automatic whole-disk target contract")
    else:
        if mac not in {item.lower() for item in answer.get("authorized_clients", [])}:
            raise AnswerSourceError("this Live Client MAC is not selected by the shared DeploymentJob")
        binding = answer.get("target_bindings", {}).get(mac)
        if not isinstance(binding, dict):
            raise AnswerSourceError("shared DeploymentJob has no stable target binding for this Live Client")
        try:
            from feclora.storage.restore_profile import RestoreTargetSelector
            RestoreTargetSelector(**binding)
        except Exception as exc:
            raise AnswerSourceError(f"shared DeploymentJob target binding is invalid: {exc}") from exc
    answer["_client_mac"] = mac
    answer["_server_address"] = answer["coordinator_address"]
    answer["_server_port"] = answer["coordinator_port"]
    try:
        from feclora.network.pxe_answer_client import _start_shared_deployment_job
        unit = _start_shared_deployment_job(answer)
    except Exception as exc:
        raise AnswerSourceError(f"cannot join the shared DeploymentJob: {exc}") from exc
    return {"started": True, "service": unit, "job_id": answer["job_id"]}


def unmount_answer_partition(mount_token: str) -> dict[str, Any]:
    record = _record(mount_token)
    mountpoint = Path(record["mountpoint"])
    if record.get("owned") is True:
        try:
            verified = subprocess.run(
                ["/usr/bin/findmnt", "-n", "-o", "SOURCE", "--mountpoint", str(mountpoint)],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=5,
            )
            source = verified.stdout.strip().split("[", 1)[0]
            if not source or os.path.realpath(source) != os.path.realpath(record["device"]):
                raise AnswerSourceError("refusing to unmount: mount source no longer matches the registered partition")
            subprocess.run(["/usr/bin/umount", str(mountpoint)], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, check=True, timeout=15)
            mountpoint.rmdir()
        except (OSError, subprocess.SubprocessError) as exc:
            raise AnswerSourceError(f"cannot safely release temporary partition mount: {exc}") from exc
    (REGISTRY / f"{mount_token}.json").unlink()
    return {"unmounted": record.get("owned") is True}
