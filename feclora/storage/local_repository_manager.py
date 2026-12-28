"""Managed repositories on already-mounted local filesystem partitions.

The manager never mounts or unmounts devices. It discovers a mounted partition,
binds its repository ID to the filesystem UUID and kernel major:minor identity,
and revalidates that identity whenever the repository is used.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any, Callable

from feclora.storage.inventory import collect_inventory


class LocalRepositoryError(RuntimeError):
    """A local filesystem repository is unavailable or cannot be trusted."""


_SUPPORTED_FILESYSTEMS = {
    "ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs"
}


class LocalRepositoryManager:
    """Discover and resolve repositories on mounted, UUID-identified partitions."""

    def __init__(
        self,
        *,
        inventory_provider: Callable[[], dict[str, Any]] = collect_inventory,
        runner: Callable[..., Any] = subprocess.run,
        which: Callable[[str], str | None] = shutil.which,
        effective_uid: Callable[[], int] = os.geteuid,
    ) -> None:
        self.inventory_provider = inventory_provider
        self.runner = runner
        self.which = which
        self.effective_uid = effective_uid

    @staticmethod
    def _identifier(uuid: str) -> str:
        return "local-" + hashlib.sha256(uuid.encode("utf-8")).hexdigest()[:20]

    def _root(self) -> None:
        if self.effective_uid() != 0:
            raise LocalRepositoryError("local repository management requires root")

    def _mount_record(self, mountpoint: str) -> dict[str, str]:
        executable = self.which("findmnt")
        if not executable:
            raise LocalRepositoryError("findmnt is required to verify local repository mounts")
        try:
            result = self.runner(
                [executable, "--json", "--mountpoint", mountpoint, "--output",
                 "TARGET,SOURCE,FSTYPE,OPTIONS,UUID,MAJ:MIN"],
                check=True, capture_output=True, text=True, timeout=10,
            )
            payload = json.loads(result.stdout)
            rows = payload.get("filesystems")
            if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
                raise LocalRepositoryError("findmnt did not return one exact mount record")
            row = rows[0]
            columns = {
                "target": "TARGET", "source": "SOURCE", "fstype": "FSTYPE",
                "options": "OPTIONS", "uuid": "UUID", "major:minor": "MAJ:MIN",
            }
            return {
                name: str(row.get(column.lower(), row.get(column)) or "")
                for name, column in columns.items()
            }
        except LocalRepositoryError:
            raise
        except Exception as exc:
            raise LocalRepositoryError(f"cannot verify local filesystem mount: {exc}") from exc

    def _devices(self) -> list[dict[str, Any]]:
        inventory = self.inventory_provider()
        result: list[dict[str, Any]] = []

        def visit(items: Any) -> None:
            if not isinstance(items, list):
                return
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "part":
                    result.append(item)
                visit(item.get("children"))

        visit(inventory.get("devices"))
        return result

    def list(self) -> list[dict[str, Any]]:
        self._root()
        result: list[dict[str, Any]] = []
        devices = self._devices()
        uuid_counts: dict[str, int] = {}
        for candidate in devices:
            candidate_uuid = candidate.get("uuid")
            if isinstance(candidate_uuid, str) and candidate_uuid:
                uuid_counts[candidate_uuid] = uuid_counts.get(candidate_uuid, 0) + 1
        for device in devices:
            uuid = device.get("uuid")
            major_minor = device.get("major_minor")
            filesystem = device.get("filesystem")
            mountpoints = device.get("mountpoints") or []
            if (not isinstance(uuid, str) or not uuid or uuid_counts.get(uuid) != 1
                    or not isinstance(major_minor, str) or not major_minor
                    or filesystem not in _SUPPORTED_FILESYSTEMS
                    or not isinstance(mountpoints, list) or len(mountpoints) != 1):
                continue
            mountpoint = mountpoints[0]
            if not isinstance(mountpoint, str) or not mountpoint.startswith("/") or mountpoint == "/":
                continue
            try:
                record = self._mount_record(mountpoint)
                if (record["target"] != mountpoint or record["uuid"] != uuid
                        or record["major:minor"] != major_minor
                        or record["fstype"] != filesystem):
                    continue
                path = Path(mountpoint)
                info = os.lstat(path)
                if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
                    continue
                if (os.major(os.stat(path).st_dev), os.minor(os.stat(path).st_dev)) != tuple(
                    int(part) for part in major_minor.split(":", 1)
                ):
                    continue
                options = set(record["options"].split(","))
                identifier = self._identifier(uuid)
                result.append({
                    "id": identifier, "provider": "local", "filesystem": filesystem,
                    "uuid": uuid, "device": device.get("path"), "major_minor": major_minor,
                    "mountpoint": mountpoint, "read_only": "ro" in options,
                    "mounted": True, "verified": True, "mount_state": "identity_verified",
                })
            except (LocalRepositoryError, OSError, ValueError):
                continue
        return result

    def contains(self, identifier: str) -> bool:
        return any(item["id"] == identifier for item in self.list())

    def _entry(self, identifier: str) -> dict[str, Any]:
        for item in self.list():
            if item["id"] == identifier:
                return item
        raise LocalRepositoryError("local repository is not mounted or its filesystem identity changed")

    def resolve(self, identifier: str, *, write: bool = False) -> str:
        self._root()
        item = self._entry(identifier)
        if write and item["read_only"]:
            raise LocalRepositoryError("local repository filesystem is mounted read-only")
        mountpoint = Path(item["mountpoint"])
        metadata = mountpoint / ".feclora"
        repository = metadata / "images"
        for directory in (metadata, repository):
            try:
                try:
                    info = os.lstat(directory)
                except FileNotFoundError:
                    if item["read_only"]:
                        raise LocalRepositoryError("read-only local repository has no initialized Feclora image directory")
                    directory.mkdir(mode=0o700)
                    info = os.lstat(directory)
            except (OSError, LocalRepositoryError) as exc:
                raise LocalRepositoryError(f"cannot prepare local repository directory: {exc}") from exc
            if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or info.st_uid != 0 or info.st_mode & 0o077):
                raise LocalRepositoryError("local repository directories must be real, private, root-owned directories")
            if not item["read_only"]:
                os.chmod(directory, 0o700)
        # Recheck the mount identity after creating the managed directory.
        current = self._entry(identifier)
        if current["uuid"] != item["uuid"] or current["major_minor"] != item["major_minor"]:
            raise LocalRepositoryError("local repository filesystem identity changed during resolution")
        return str(repository)

    def mount(self, device_path: str) -> dict[str, Any]:
        """Mount one explicitly selected, UUID-identified data partition under /run."""
        self._root()
        if not isinstance(device_path, str) or not device_path.startswith("/dev/") or "\x00" in device_path:
            raise LocalRepositoryError("a block-device path under /dev is required")
        matches = [item for item in self._devices() if item.get("path") == device_path]
        if len(matches) != 1:
            raise LocalRepositoryError("selected partition is missing or ambiguous")
        device = matches[0]
        uuid = device.get("uuid")
        filesystem = device.get("filesystem")
        major_minor = device.get("major_minor")
        if (not isinstance(uuid, str) or not uuid
                or sum(1 for item in self._devices() if item.get("uuid") == uuid) != 1):
            raise LocalRepositoryError("selected partition must have a unique filesystem UUID")
        if filesystem not in _SUPPORTED_FILESYSTEMS or not isinstance(major_minor, str):
            raise LocalRepositoryError("selected partition filesystem is not supported")
        if device.get("mountpoints"):
            raise LocalRepositoryError("selected partition is already mounted")
        try:
            info = os.stat(device_path)
            if not stat.S_ISBLK(info.st_mode):
                raise LocalRepositoryError("selected path is not a block device")
            if f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}" != major_minor:
                raise LocalRepositoryError("selected block-device identity changed")
        except OSError as exc:
            raise LocalRepositoryError(f"cannot verify selected block device: {exc}") from exc
        root = Path("/run/feclora-local-repositories")
        mountpoint = root / self._identifier(uuid)
        mounted_by_this_call = False
        try:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            root_info = os.lstat(root)
            if (not stat.S_ISDIR(root_info.st_mode) or stat.S_ISLNK(root_info.st_mode)
                    or root_info.st_uid != 0 or root_info.st_mode & 0o077):
                raise LocalRepositoryError("local repository mount directory is unsafe")
            os.chmod(root, 0o700)
            mountpoint.mkdir(mode=0o700, exist_ok=True)
            mount_info = os.lstat(mountpoint)
            if (not stat.S_ISDIR(mount_info.st_mode) or stat.S_ISLNK(mount_info.st_mode)
                    or mount_info.st_uid != 0 or mount_info.st_mode & 0o077):
                raise LocalRepositoryError("local repository mountpoint is unsafe")
            executable = self.which("mount")
            if not executable:
                raise LocalRepositoryError("mount is required to attach local repositories")
            self.runner(
                [executable, "-t", filesystem, "-o", "nosuid,nodev,noexec",
                 "--", device_path, str(mountpoint)],
                check=True, capture_output=True, text=True, timeout=30,
            )
            mounted_by_this_call = True
            mounted = self._entry(self._identifier(uuid))
            if (mounted["uuid"] != uuid or mounted["major_minor"] != major_minor
                    or mounted["mountpoint"] != str(mountpoint)):
                raise LocalRepositoryError("mounted filesystem identity does not match selected partition")
            return mounted
        except Exception as exc:
            # Do not leave a mount behind when post-mount identity verification fails.
            if mounted_by_this_call:
                try:
                    current = self._mount_record(str(mountpoint))
                    if current.get("target") == str(mountpoint):
                        umount = self.which("umount")
                        if umount:
                            self.runner([umount, "--", str(mountpoint)], check=True,
                                        capture_output=True, text=True, timeout=30)
                except Exception:
                    pass
            if isinstance(exc, LocalRepositoryError):
                raise
            raise LocalRepositoryError(f"cannot mount selected local repository: {exc}") from exc

    def unmount(self, identifier: str) -> dict[str, Any]:
        """Unmount only Feclora-managed mounts, refusing while a consumer holds a shared lock."""
        self._root()
        item = self._entry(identifier)
        expected = Path("/run/feclora-local-repositories") / identifier
        if Path(item["mountpoint"]) != expected:
            raise LocalRepositoryError("refusing to unmount a filesystem outside Feclora's managed mount directory")
        lock_root = Path("/run/feclora-local-repository-locks")
        lock_root.mkdir(mode=0o700, exist_ok=True)
        root_info = os.lstat(lock_root)
        if (not stat.S_ISDIR(root_info.st_mode) or stat.S_ISLNK(root_info.st_mode)
                or root_info.st_uid != 0 or root_info.st_mode & 0o077):
            raise LocalRepositoryError("local repository lock directory is unsafe")
        os.chmod(lock_root, 0o700)
        lock_path = lock_root / f"{identifier}.lock"
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(lock_path, flags, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
                raise LocalRepositoryError("local repository usage lock is unsafe")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise LocalRepositoryError("local repository is busy with an active image operation") from exc
            current = self._entry(identifier)
            if current["uuid"] != item["uuid"] or current["major_minor"] != item["major_minor"]:
                raise LocalRepositoryError("local repository identity changed before unmount")
            executable = self.which("umount")
            if not executable:
                raise LocalRepositoryError("umount is required to detach local repositories")
            self.runner([executable, "--", item["mountpoint"]], check=True,
                        capture_output=True, text=True, timeout=30)
            return {"id": identifier, "mounted": False, "unmounted": True}
        except LocalRepositoryError:
            raise
        except Exception as exc:
            raise LocalRepositoryError(f"cannot unmount local repository: {exc}") from exc
        finally:
            os.close(fd)

    def acquire_usage_lock(self, identifier: str) -> int:
        self._entry(identifier)
        lock_root = Path("/run/feclora-local-repository-locks")
        try:
            lock_root.mkdir(mode=0o700, exist_ok=True)
            root_info = os.lstat(lock_root)
            if (not stat.S_ISDIR(root_info.st_mode) or stat.S_ISLNK(root_info.st_mode)
                    or root_info.st_uid != 0 or root_info.st_mode & 0o077):
                raise LocalRepositoryError("local repository lock directory is unsafe")
            os.chmod(lock_root, 0o700)
        except (OSError, LocalRepositoryError) as exc:
            raise LocalRepositoryError(f"cannot prepare local repository lock directory: {exc}") from exc
        lock_path = lock_root / f"{identifier}.lock"
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(lock_path, flags, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
                raise LocalRepositoryError("local repository usage lock is not a private root-owned regular file")
            fcntl.flock(fd, fcntl.LOCK_SH)
            return fd
        except Exception:
            os.close(fd)
            raise
