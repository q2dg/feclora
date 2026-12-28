"""Fetch a shared HTTP answer and restore through Feclora repository managers.

The JSON is treated as operator-authorized because this deployment explicitly
trusts its configured PXE HTTP server. Repository credentials remain in the
Live client's normal protected configuration.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
import re
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from feclora.network.pxe_answer import MAX_ANSWER_BYTES, PXEAnswerError, parse_pxe_answer
from feclora.storage.image_manifest import ImageManifest, ManifestValidationError
from feclora.storage.restore_profile import RestoreTargetSelector
from feclora.storage.inventory import collect_inventory, select_unique_internal_disk
from feclora.deployment.restore_execution import execute_restore
from feclora.storage.operation_log import operation_record, record_progress
from feclora.network.pxe_boot_request import (
    PXEBootRequestError,
    parse_pxe_boot_request,
)


class PXEAnswerClientError(RuntimeError):
    """The Live client could not safely retrieve its PXE answer."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request: Any, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> None:
        return None


def _download_answer(url: str, *, timeout: float = 15.0) -> bytes:
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "Feclora-PXE/1"},
        method="GET",
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise PXEAnswerClientError(f"PXE answer server returned HTTP {response.status}")
            content_type = response.headers.get_content_type()
            if content_type not in {"application/json", "application/octet-stream"}:
                raise PXEAnswerClientError("PXE answer server returned an unexpected content type")
            declared = response.headers.get("Content-Length")
            if declared is not None:
                try:
                    if int(declared) > MAX_ANSWER_BYTES:
                        raise PXEAnswerClientError("PXE answer exceeds the 64 KiB size limit")
                except ValueError as exc:
                    raise PXEAnswerClientError("PXE answer server returned an invalid Content-Length") from exc
            chunks = bytearray()
            while len(chunks) <= MAX_ANSWER_BYTES:
                chunk = response.read(min(8192, MAX_ANSWER_BYTES + 1 - len(chunks)))
                if not chunk:
                    break
                chunks.extend(chunk)
            if not chunks or len(chunks) > MAX_ANSWER_BYTES:
                raise PXEAnswerClientError("PXE answer must be non-empty and at most 64 KiB")
            return bytes(chunks)
    except PXEAnswerClientError:
        raise
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        raise PXEAnswerClientError(f"cannot download PXE answer over HTTP: {exc}") from exc


def _publish_runtime_answer(raw: bytes, destination: str | os.PathLike[str]) -> Path:
    target = Path(destination)
    parent = target.parent
    try:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent_info = os.lstat(parent)
        if (not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode)
                or parent_info.st_uid != os.geteuid() or parent_info.st_mode & 0o077):
            raise PXEAnswerClientError("PXE runtime answer directory must be root-owned and mode 0700")
        if os.path.lexists(target):
            info = os.lstat(target)
            if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != os.geteuid():
                raise PXEAnswerClientError("existing PXE runtime answer path is unsafe")
        fd, temporary = tempfile.mkstemp(prefix=".answer-", dir=parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, target)
            directory_fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except Exception:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            raise
    except PXEAnswerClientError:
        raise
    except OSError as exc:
        raise PXEAnswerClientError(f"cannot safely store PXE answer in Live runtime: {exc}") from exc
    return target


def _discover_dhcp_answer_url() -> str | None:
    """Read Feclora's private DHCP option 224 from the active NetworkManager lease."""
    try:
        result = subprocess.run(
            ["nmcli", "-g", "DHCP4.OPTION", "device", "show"],
            check=False, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    urls = set()
    for line in result.stdout.splitlines():
        key, separator, value = line.partition("=")
        candidate = value.strip()
        if separator and key.strip().lower() in {"224", "option_224"} and candidate.startswith(("http://", "https://")):
            urls.add(candidate)
    if not urls:
        return None
    if len(urls) != 1:
        raise PXEAnswerClientError("NetworkManager reports conflicting Feclora DHCP answer URLs")
    return next(iter(urls))


def fetch_live_pxe_answer(
    command_line: str | None = None,
    *,
    destination: str | os.PathLike[str] = "/run/feclora/pxe/answer.json",
    downloader: Any = _download_answer,
    dhcp_url_provider: Any = _discover_dhcp_answer_url,
) -> dict[str, Any] | None:
    """Fetch the shared unattended answer; ordinary Live boots remain interactive when none is published."""
    if command_line is None:
        try:
            command_line = Path("/proc/cmdline").read_text(encoding="ascii")
        except OSError as exc:
            raise PXEAnswerClientError(f"cannot read Live kernel command line: {exc}") from exc
    try:
        request = parse_pxe_boot_request(command_line)
    except PXEBootRequestError as exc:
        raise PXEAnswerClientError(f"invalid PXE boot handoff: {exc}") from exc
    if request.mode == "interactive":
        # Generic ISO boots remain independent of DHCP. Only an explicit
        # interactive PXE admission handoff identifies a coordinated job.
        if request.job_id is None:
            return None
        return {
            "schema_version": 2, "job_id": request.job_id,
            "coordinator_address": request.server_address,
            "coordinator_port": request.coordinator_port,
            "_client_mac": request.client_mac,
            "_interactive_pxe": True,
        }
    if not request.answer_url:
        raise PXEAnswerClientError("unattended Live boot has no answer URL")
    raw = downloader(request.answer_url)
    try:
        answer = parse_pxe_answer(raw)
    except PXEAnswerError as exc:
        raise PXEAnswerClientError(f"invalid PXE answer document: {exc}") from exc
    if answer.get("schema_version") == 2 and answer.get("admission_mode") == "unattended":
        if request.job_id is not None and answer.get("job_id") != request.job_id:
            raise PXEAnswerClientError("downloaded DeploymentJob UUID does not match the boot handoff")
        client_mac = request.client_mac
        if client_mac is None:
            try:
                from feclora.deployment.runtime_config import load_client_runtime_config
                client_mac = load_client_runtime_config(
                    "/etc/feclora/deployment-client.json",
                ).mac_address
            except Exception as exc:
                raise PXEAnswerClientError(
                    f"cannot determine this Live Client's MAC for the shared answer: {exc}"
                ) from exc
        if not isinstance(client_mac, str):
            raise PXEAnswerClientError("cannot determine this Live Client's operational MAC identity")
        coordinator_address = answer.get("coordinator_address")
        coordinator_port = answer.get("coordinator_port")
        if (not isinstance(coordinator_address, str)
                or isinstance(coordinator_port, bool)
                or not isinstance(coordinator_port, int)
                or not 1024 <= coordinator_port <= 65535):
            raise PXEAnswerClientError("shared DeploymentJob does not contain a valid coordinator address and port")
        answer["_client_mac"] = client_mac.lower()
        answer["_server_address"] = coordinator_address
        answer["_server_port"] = coordinator_port
    _publish_runtime_answer(raw, destination)
    return answer



def _flatten_devices(devices: Any) -> list[dict[str, Any]]:
    flattened: list[dict[str, Any]] = []
    pending = list(devices) if isinstance(devices, list) else []
    while pending:
        device = pending.pop()
        if not isinstance(device, dict):
            continue
        flattened.append(device)
        children = device.get("children")
        if isinstance(children, list):
            pending.extend(children)
    return flattened


def _resolve_target(
    answer: dict[str, Any], client_mac: str | None = None,
    *, source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if answer.get("boot_method") == "pxe":
        if not client_mac:
            raise PXEAnswerClientError("PXE DeploymentJob target resolution requires the client MAC")
        selector_data = answer.get("target_bindings", {}).get(client_mac)
        if not isinstance(selector_data, dict):
            if source is None:
                raise PXEAnswerClientError("PXE DeploymentJob has no target binding or image geometry for automatic selection")
            try:
                inventory = collect_inventory()
                target = select_unique_internal_disk(inventory.get("devices"), source)
            except Exception as exc:
                raise PXEAnswerClientError(f"cannot select the unique compatible internal restore disk: {exc}") from exc
            path = target.get("path")
            if not isinstance(path, str) or not path.startswith("/dev/"):
                raise PXEAnswerClientError("resolved PXE target has no valid block-device path")
            return target
    else:
        selector_data = answer["target"]
    selector = RestoreTargetSelector(**selector_data)
    try:
        inventory = collect_inventory()
    except Exception as exc:
        raise PXEAnswerClientError(f"cannot inventory disks before unattended restore: {exc}") from exc
    matches = [
        item for item in _flatten_devices(inventory.get("devices"))
        if item.get("type") == "disk" and selector.matches(item)
    ]
    if len(matches) != 1:
        raise PXEAnswerClientError(
            f"PXE target selector matched {len(matches)} whole disks; exactly one is required"
        )
    target = matches[0]
    path = target.get("path")
    if not isinstance(path, str) or not path.startswith("/dev/"):
        raise PXEAnswerClientError("resolved PXE target has no valid block-device path")
    return target


def _revalidate_target(
    selector: RestoreTargetSelector, expected_path: str,
    *, source: dict[str, Any] | None = None,
) -> None:
    try:
        inventory = collect_inventory()
    except Exception as exc:
        raise PXEAnswerClientError(f"cannot recheck PXE target immediately before write: {exc}") from exc
    matches = [
        item for item in _flatten_devices(inventory.get("devices"))
        if item.get("type") == "disk" and selector.matches(item)
    ]
    if len(matches) != 1 or matches[0].get("path") != expected_path:
        raise PXEAnswerClientError("PXE target identity or device path changed before the first write")
    if source is not None:
        try:
            selected = select_unique_internal_disk(inventory.get("devices"), source)
        except Exception as exc:
            raise PXEAnswerClientError(f"internal restore disk eligibility changed before the first write: {exc}") from exc
        if selected.get("path") != expected_path:
            raise PXEAnswerClientError("unique internal restore disk changed before the first write")



def _wait_for_age_passphrase(
    secret_path: str | os.PathLike[str] = "/run/feclora/pxe/age-passphrase",
    *,
    timeout: float = 300.0,
) -> str:
    """Wait for a one-shot passphrase submitted through the local privileged API."""
    import time

    path = Path(secret_path)
    marker = path.with_name(path.name + "-needed")
    try:
        marker_fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(marker_fd)
    except FileExistsError as exc:
        raise PXEAnswerClientError("another PXE age passphrase request is already pending") from exc
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                secret_fd = os.open(
                    path,
                    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                )
            except FileNotFoundError:
                time.sleep(0.25)
                continue
            except OSError as exc:
                raise PXEAnswerClientError("cannot safely open submitted age passphrase") from exc
            try:
                info = os.fstat(secret_fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or info.st_mode & 0o077 or info.st_size > 1024):
                    raise PXEAnswerClientError("submitted age passphrase file is unsafe")
                chunks = bytearray()
                while len(chunks) <= 1024:
                    chunk = os.read(secret_fd, 1025 - len(chunks))
                    if not chunk:
                        break
                    chunks.extend(chunk)
                if len(chunks) > 1024:
                    raise PXEAnswerClientError("submitted age passphrase file exceeds 1024 bytes")
                try:
                    value = bytes(chunks).decode("utf-8")
                except UnicodeError as exc:
                    raise PXEAnswerClientError("submitted age passphrase is not valid UTF-8") from exc
            finally:
                os.close(secret_fd)
            try:
                path.unlink()
            except OSError as exc:
                raise PXEAnswerClientError("cannot remove one-shot age passphrase after reading") from exc
            if (not value or any(char in value for char in "\r\n\x00")):
                raise PXEAnswerClientError("age passphrase must be 1-1024 UTF-8 bytes without line breaks")
            return value
        raise PXEAnswerClientError("timed out waiting for the age passphrase in the Live interface")
    finally:
        for stale in (path, marker):
            try:
                stale.unlink()
            except FileNotFoundError:
                pass


def _clear_stale_age_passphrase_files(directory: str | os.PathLike[str] = "/run/feclora/pxe") -> None:
    """Remove one-shot secret files left by an interrupted helper process."""
    root = Path(directory)
    for candidate in [root / "age-passphrase", root / "age-passphrase-needed", *root.glob(".age-passphrase-*")]:
        try:
            info = os.lstat(candidate)
        except FileNotFoundError:
            continue
        if (stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)
                and info.st_uid == os.geteuid() and not info.st_mode & 0o077):
            candidate.unlink()


@contextmanager
def _managed_repository(repository_id: str, image_id: str):
    """Resolve an existing Feclora repository using its normal manager and credentials."""
    from feclora.storage.s3_repository_manager import (
        REGISTRY as S3_REGISTRY, S3RepositoryManager,
    )

    if os.path.lexists(S3_REGISTRY):
        s3_manager = S3RepositoryManager(registry=S3_REGISTRY)
        s3_ids = {item["id"] for item in s3_manager.list()}
    else:
        s3_manager = None
        s3_ids = set()
    if repository_id in s3_ids:
        from feclora.storage.repository_manager import (
            REGISTRY as REMOTE_REGISTRY, RemoteRepositoryManager,
        )
        if RemoteRepositoryManager(registry=REMOTE_REGISTRY).contains(repository_id):
            raise PXEAnswerClientError(
                "repository ID is ambiguous: it exists in both filesystem and S3 repositories"
            )
        usage_fd = s3_manager.acquire_usage_lock(repository_id)
        try:
            object_repository = s3_manager.repository(repository_id)
            with tempfile.TemporaryDirectory(prefix="feclora-pxe-s3-") as temporary:
                root = Path(temporary)
                os.chmod(root, 0o700)
                object_repository.download_image_set(image_id, root)
                # The manager's object repository contains decrypted S3
                # credentials in its client configuration. Do not retain that
                # object while the disk restore runs from the local download.
                del object_repository
                yield root
        finally:
            os.close(usage_fd)
        return

    from feclora.storage.repository_manager import (
        REGISTRY as REMOTE_REGISTRY, RemoteRepositoryManager,
    )

    if not os.path.lexists(REMOTE_REGISTRY):
        raise PXEAnswerClientError("selected repository ID is not configured in the Live client's Feclora repository managers")
    manager = RemoteRepositoryManager(registry=REMOTE_REGISTRY)
    definitions = {item["id"]: item for item in manager.list()}
    if repository_id not in definitions:
        raise PXEAnswerClientError("selected repository ID is not configured in the Live client's Feclora repository managers")
    lease_fd = None
    mounted_by_us = False
    try:
        lease_fd, mounted_by_us = manager.ensure_mounted_and_acquire_usage_lock(repository_id)
        repository_path = Path(manager.resolve(repository_id, write=False))
        yield repository_path
    finally:
        if lease_fd is not None:
            os.close(lease_fd)
        if mounted_by_us:
            manager.unmount(repository_id)


def _pxe_report_callback() -> Any:
    """Build a best-effort HTTP reporter from the per-job Live kernel handoff."""
    import json
    import shlex
    import uuid
    from urllib.parse import urlsplit

    try:
        tokens = shlex.split(Path("/proc/cmdline").read_text(encoding="ascii"))
        values = {}
        for token in tokens:
            key, separator, value = token.partition("=")
            if separator and key in {"feclora.pxe_job_id", "feclora.pxe_answer_url", "feclora.pxe_client_mac"}:
                values[key] = value
        job_id = values.get("feclora.pxe_job_id", "")
        answer_url = values.get("feclora.pxe_answer_url", "")
        mac = values.get("feclora.pxe_client_mac", "").lower()
        parsed = urlsplit(answer_url)
        if (not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", job_id)
                or parsed.scheme != "http" or not parsed.hostname
                or parsed.path != f"/answers/{job_id}/answer.json"
                or not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac)):
            return None
        endpoint = f"http://{parsed.hostname}:{parsed.port or 80}/pxe/report/{job_id}"
    except (OSError, UnicodeError, ValueError):
        return None

    def report(event: dict[str, Any]) -> None:
        allowed = ("operation_id", "operation", "timestamp", "status", "target",
                   "image_id", "bytes_done", "bytes_total", "error_type", "error")
        payload_event = {key: event[key] for key in allowed if key in event}
        payload_event["event_id"] = str(uuid.uuid4())
        body = json.dumps({"client_mac": mac, "event": payload_event}).encode("utf-8")
        request = urllib.request.Request(
            endpoint, data=body,
            headers={"Content-Type": "application/json", "Accept": "text/plain",
                     "User-Agent": "Feclora-PXE-Reporter/1"},
            method="POST",
        )
        try:
            opener = urllib.request.build_opener(_NoRedirect)
            with opener.open(request, timeout=3.0) as response:
                # A report is advisory; the restore must continue if the Server
                # is offline, the job was revoked, or HTTP delivery fails.
                response.read(128)
        except (OSError, urllib.error.URLError, TimeoutError):
            return

    return report


def execute_live_pxe_restore(
    answer: dict[str, Any],
    *,
    operation_log: str | os.PathLike[str] = "/var/lib/feclora/pxe/operations.jsonl",
    passphrase_provider: Any = _wait_for_age_passphrase,
    client_mac: str | None = None,
) -> str:
    """Restore from a repository selected through Feclora's normal managers."""
    repository_id = answer.get("repository_id")
    if not isinstance(repository_id, str):
        raise PXEAnswerClientError("PXE answer has no managed repository ID")
    if client_mac is None:
        client_mac = answer.get("_client_mac")
    if answer.get("boot_method") == "pxe" and not isinstance(client_mac, str):
        raise PXEAnswerClientError("PXE client MAC identity is unavailable")
    automatic_target = answer.get("boot_method") == "pxe" and not answer.get("target_bindings")
    selector_data = None if automatic_target else (
        answer.get("target_bindings", {}).get(client_mac)
        if answer.get("boot_method") == "pxe" else answer["target"]
    )
    if not automatic_target and not isinstance(selector_data, dict):
        raise PXEAnswerClientError("PXE DeploymentJob has no stable target binding for this client")
    selector = RestoreTargetSelector(**selector_data) if selector_data is not None else None

    with _managed_repository(repository_id, answer["image_id"]) as repository:
        manifest_path = repository / f"{answer['image_id']}.manifest.json"
        try:
            info = os.lstat(manifest_path)
            if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or info.st_size > 1024 * 1024):
                raise PXEAnswerClientError("PXE image manifest must be a regular file no larger than 1 MiB")
            manifest_raw = manifest_path.read_bytes()
            if len(manifest_raw) > 1024 * 1024:
                raise PXEAnswerClientError("PXE image manifest exceeds the 1 MiB size limit")
            manifest = ImageManifest.from_json(manifest_raw.decode("utf-8"))
        except (OSError, UnicodeError, ManifestValidationError) as exc:
            raise PXEAnswerClientError(f"cannot load managed repository image manifest: {exc}") from exc
        if manifest.image_id != answer["image_id"] or manifest.image_type != "disk":
            raise PXEAnswerClientError("PXE answer requires a matching whole-disk image manifest")
        source_geometry = None
        if automatic_target:
            source_size = getattr(manifest, "source_size_bytes", None)
            logical_sector_size = getattr(manifest, "logical_sector_size", None)
            if (isinstance(source_size, bool) or not isinstance(source_size, int)
                    or source_size <= 0
                    or isinstance(logical_sector_size, bool)
                    or not isinstance(logical_sector_size, int)
                    or logical_sector_size <= 0):
                raise PXEAnswerClientError(
                    "PXE image manifest lacks valid source disk geometry for automatic target selection"
                )
            source_geometry = {
                "type": "disk",
                "path": "/dev/feclora-image-source",
                "size_bytes": source_size,
                "logical_sector_size": logical_sector_size,
                "mountpoints": [],
            }
        target = _resolve_target(
            answer, client_mac=client_mac, source=source_geometry,
        )
        target_path = target["path"]
        if selector is None:
            selector = RestoreTargetSelector(
                wwn=target.get("wwn"), serial=target.get("serial"),
            )
        if any(item.encryption not in {"none", "age"} for item in manifest.artifacts):
            raise PXEAnswerClientError("image set uses an unsupported encryption format")
        age_passphrase = passphrase_provider() if any(
            item.encryption == "age" for item in manifest.artifacts
        ) else None
        try:
            with operation_record(
                "restore_disk", target_path, image_id=answer["image_id"], log_path=operation_log,
                event_callback=_pxe_report_callback(),
            ):
                def before_write() -> None:
                    _revalidate_target(
                        selector, target_path,
                        source=source_geometry if automatic_target else None,
                    )

                try:
                    execute_restore(
                        str(manifest_path), str(repository), target_path,
                        target_type="disk",
                        confirmation=f"ERASE {target_path}",
                        age_passphrase=age_passphrase,
                        progress_callback=record_progress,
                        pre_write_callback=before_write,
                    )
                except Exception as exc:
                    raise PXEAnswerClientError(f"PXE whole-disk restore failed: {exc}") from exc
        finally:
            age_passphrase = None
    return target_path


def _start_shared_deployment_job(
    answer: dict[str, Any], *,
    request_directory: str | os.PathLike[str] = "/var/lib/feclora/client-jobs",
) -> str:
    """Hand the shared answer to the authenticated persistent Client runtime."""
    from feclora.deployment.runtime_config import load_client_runtime_config

    job_id = answer.get("job_id")
    host = answer.get("_server_address", answer.get("coordinator_address"))
    if not isinstance(job_id, str) or not isinstance(host, str) or not host:
        raise PXEAnswerClientError("shared PXE DeploymentJob is missing its job ID or Server address")
    config = load_client_runtime_config("/etc/feclora/deployment-client.json")
    port = answer.get("_server_port", answer.get("coordinator_port"))
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise PXEAnswerClientError("shared DeploymentJob has no valid coordinator control port")
    request_directory = Path(request_directory)
    try:
        request_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = os.lstat(request_directory)
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or info.st_uid != 0 or info.st_mode & 0o077):
            raise PXEAnswerClientError("Client job directory must be a private root-owned directory")
        request_path = request_directory / f"{job_id}.request.json"
        request = {
            "schema_version": 1,
            "job_id": job_id,
            "host": host,
            "port": port,
            "device_path": None,
            "confirmation": None,
            "compression": "none",
            "network_interface": None,
            "image_encrypt": False,
            "image_sign": False,
            "unattended": True,
        }
        fd = os.open(
            request_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            import json
            json.dump(request, stream, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        directory_fd = os.open(request_directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except FileExistsError as exc:
        raise PXEAnswerClientError("this shared DeploymentJob already has a local Client request") from exc
    except OSError as exc:
        raise PXEAnswerClientError(f"cannot persist shared Client deployment request: {exc}") from exc

    unit = f"feclora-client@{job_id}.service"
    try:
        result = subprocess.run(
            ["/usr/bin/systemctl", "start", "--no-block", unit],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            check=False, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        request_path.unlink(missing_ok=True)
        raise PXEAnswerClientError(f"cannot start Client deployment service: {exc}") from exc
    if result.returncode != 0:
        request_path.unlink(missing_ok=True)
        detail = (result.stderr or result.stdout or "systemd rejected the Client job").strip()[:256]
        raise PXEAnswerClientError(f"cannot start Client deployment service: {detail}")
    return unit


def _start_interactive_pxe_client_job(
    handoff: dict[str, Any], *,
    request_directory: str | os.PathLike[str] = "/var/lib/feclora/client-jobs",
    marker_path: str | os.PathLike[str] = "/run/feclora/pxe/interactive-job.json",
) -> str:
    """Start a persistent interactive Client session and publish its local UI handoff."""
    import ipaddress
    job_id = handoff.get("job_id")
    host = handoff.get("coordinator_address")
    port = handoff.get("coordinator_port")
    mac = handoff.get("_client_mac")
    try:
        from uuid import UUID
        canonical = str(UUID(job_id))
        address = ipaddress.ip_address(host)
    except (ValueError, TypeError, AttributeError) as exc:
        raise PXEAnswerClientError("interactive PXE handoff has an invalid job or coordinator identity") from exc
    if (canonical != job_id or address.version != 4 or address.is_unspecified
            or address.is_loopback or address.is_multicast
            or isinstance(port, bool) or not isinstance(port, int)
            or not 1024 <= port <= 65535
            or not isinstance(mac, str) or not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac)):
        raise PXEAnswerClientError("interactive PXE handoff is missing its coordinator or client identity")
    request_root = Path(request_directory)
    marker = Path(marker_path)
    request_path = request_root / f"{job_id}.request.json"
    try:
        request_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        for directory in (request_root, marker.parent):
            info = os.lstat(directory)
            if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or info.st_uid != os.geteuid() or info.st_mode & 0o077):
                raise PXEAnswerClientError("interactive PXE runtime directories must be private and root-owned")
        request = {
            "schema_version": 1, "job_id": job_id, "host": str(address),
            "port": port, "client_mac": mac, "device_path": None,
            "confirmation": None, "compression": "none",
            "network_interface": None, "source_address": None,
            "image_encrypt": False, "image_sign": False,
            "unattended": False, "pxe_interactive": True,
        }
        marker_data = {
            "schema_version": 1, "job_id": job_id, "host": str(address),
            "port": port, "client_mac": mac,
        }
        created = []
        try:
            for path, value in ((request_path, request), (marker, marker_data)):
                fd, temporary = tempfile.mkstemp(prefix=".pxe-client-", dir=path.parent)
                try:
                    os.fchmod(fd, 0o600)
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        import json
                        json.dump(value, stream, sort_keys=True, separators=(",", ":"))
                        stream.write("\n")
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.link(temporary, path, follow_symlinks=False)
                    os.unlink(temporary)
                    created.append(path)
                except Exception:
                    try:
                        os.unlink(temporary)
                    except OSError:
                        pass
                    raise
            for directory in (request_root, marker.parent):
                directory_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        except Exception:
            for path in created:
                path.unlink(missing_ok=True)
            raise
    except PXEAnswerClientError:
        raise
    except FileExistsError as exc:
        raise PXEAnswerClientError("interactive PXE Client request or marker already exists") from exc
    except OSError as exc:
        raise PXEAnswerClientError(f"cannot persist interactive PXE Client handoff: {exc}") from exc
    unit = f"feclora-client@{job_id}.service"
    try:
        result = subprocess.run(
            ["/usr/bin/systemctl", "start", "--no-block", unit],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            check=False, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        request_path.unlink(missing_ok=True)
        marker.unlink(missing_ok=True)
        raise PXEAnswerClientError(f"cannot start interactive Client service: {exc}") from exc
    if result.returncode != 0:
        request_path.unlink(missing_ok=True)
        marker.unlink(missing_ok=True)
        detail = (result.stderr or result.stdout or "systemd rejected the Client job").strip()[:256]
        raise PXEAnswerClientError(f"cannot start interactive Client service: {detail}")
    return unit


def main() -> int:
    try:
        _clear_stale_age_passphrase_files()
        answer = fetch_live_pxe_answer()
    except (PXEAnswerClientError, ValueError, OSError) as exc:
        print(f"feclora-pxe-answer: {exc}", file=sys.stderr)
        return 1
    if answer is None:
        return 0
    try:
        if answer.get("_interactive_pxe") is True:
            unit = _start_interactive_pxe_client_job(answer)
            print(f"Interactive PXE Client session started and waiting for local target approval: {unit}")
            return 0
        if answer.get("schema_version") == 2 and answer.get("start_policy") == "automatic":
            unit = _start_shared_deployment_job(answer)
            print(f"Shared unattended DeploymentJob submitted to plain-TCP Client runtime: {unit}")
            return 0
        target = execute_live_pxe_restore(answer, client_mac=answer.get("_client_mac"))
    except (PXEAnswerClientError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"feclora-pxe-answer: {exc}", file=sys.stderr)
        return 1
    print(f"PXE restore completed and read-back verified: {answer['image_id']} -> {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
