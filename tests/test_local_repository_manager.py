from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from feclora.storage.local_repository_manager import (
    LocalRepositoryError,
    LocalRepositoryManager,
)


class LocalRepositoryManagerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.mountpoint = Path(self.temporary.name) / "data"
        self.mountpoint.mkdir()
        device = os.stat(self.mountpoint).st_dev
        self.major_minor = f"{os.major(device)}:{os.minor(device)}"
        self.uuid = "test-filesystem-uuid"
        self.device = {
            "type": "part",
            "path": "/dev/loop0p2",
            "uuid": self.uuid,
            "major_minor": self.major_minor,
            "filesystem": "ext4",
            "mountpoints": [str(self.mountpoint)],
            "children": [],
        }
        self.record = {
            "target": str(self.mountpoint),
            "source": "/dev/loop0p2",
            "fstype": "ext4",
            "options": "rw,relatime",
            "uuid": self.uuid,
            "major:minor": self.major_minor,
        }

    def tearDown(self):
        self.temporary.cleanup()

    def manager(self, *, device=None, record=None):
        current = self.device if device is None else device
        mount = self.record if record is None else record

        def runner(_command, **_kwargs):
            return subprocess.CompletedProcess(
                args=[], returncode=0,
                stdout=json.dumps({"filesystems": [mount]}), stderr="",
            )

        return LocalRepositoryManager(
            inventory_provider=lambda: {"devices": [current]},
            runner=runner,
            which=lambda _name: "/usr/bin/findmnt",
            effective_uid=lambda: 0,
        )

    def test_lists_only_uuid_and_kernel_identity_verified_mounted_partitions(self):
        manager = self.manager()
        repositories = manager.list()
        self.assertEqual(len(repositories), 1)
        repository = repositories[0]
        self.assertEqual(repository["provider"], "local")
        self.assertEqual(repository["uuid"], self.uuid)
        self.assertEqual(repository["major_minor"], self.major_minor)
        self.assertTrue(repository["verified"])
        self.assertFalse(repository["read_only"])

    def test_repository_id_is_stable_and_does_not_expose_device_path(self):
        manager = self.manager()
        first = manager.list()[0]["id"]
        second = manager.list()[0]["id"]
        self.assertEqual(first, second)
        self.assertTrue(first.startswith("local-"))
        self.assertNotIn("loop", first)

    def test_rejects_mount_uuid_or_kernel_identity_drift(self):
        record = {**self.record, "uuid": "different-filesystem"}
        self.assertEqual(self.manager(record=record).list(), [])

        record = {**self.record, "major:minor": "999:999"}
        self.assertEqual(self.manager(record=record).list(), [])

    def test_rejects_root_and_unmounted_filesystems(self):
        root_device = {**self.device, "mountpoints": ["/"]}
        self.assertEqual(self.manager(device=root_device).list(), [])
        unmounted = {**self.device, "mountpoints": []}
        self.assertEqual(self.manager(device=unmounted).list(), [])

    def test_duplicate_filesystem_uuids_are_not_selected_ambiguously(self):
        duplicate = {**self.device, "path": "/dev/loop1p2", "major_minor": "7:2"}
        manager = LocalRepositoryManager(
            inventory_provider=lambda: {"devices": [self.device, duplicate]},
            runner=lambda _command, **_kwargs: subprocess.CompletedProcess(
                args=[], returncode=0,
                stdout=json.dumps({"filesystems": [self.record]}), stderr="",
            ),
            which=lambda _name: "/usr/bin/findmnt",
            effective_uid=lambda: 0,
        )
        self.assertEqual(manager.list(), [])

    def test_read_only_mount_is_reported_but_not_writable(self):
        record = {**self.record, "options": "ro,relatime"}
        repository = self.manager(record=record).list()[0]
        self.assertTrue(repository["read_only"])

    def test_requires_root_for_repository_management(self):
        manager = LocalRepositoryManager(
            inventory_provider=lambda: {"devices": []},
            which=lambda _name: "/usr/bin/findmnt",
            effective_uid=lambda: 1000,
        )
        with self.assertRaises(LocalRepositoryError):
            manager.list()


if __name__ == "__main__":
    unittest.main()
