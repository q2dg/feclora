import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from feclora.deployment.recipient_inventory_refresh import (
    RecipientInventoryError, refresh_client_age_recipients,
)


class RecipientInventoryRefreshTests(unittest.TestCase):
    def test_refresh_client_age_recipients_verifies_own_identity_and_atomically_installs(self):
        recipient = "age1" + "a" * 40
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "usb"
            media.mkdir()
            source = media / "age-recipients.txt"
            source.write_text(recipient + "\n", encoding="ascii")
            identity = root / "client.age"
            identity.write_text("private identity stays local", encoding="ascii")
            destination = root / "installed-recipients.txt"
            config = SimpleNamespace(
                age_identity_file=str(identity),
                age_recipients_file=str(destination),
            )
            real_lstat = os.lstat
            def lstat(path):
                if os.fspath(path) == str(identity):
                    return SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=0)
                if os.fspath(path) == str(root):
                    return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)
                return real_lstat(path)
            def mutate_media_after_identity_check(*args, **kwargs):
                source.write_text("age1" + "c" * 40 + "\\n", encoding="ascii")
                return SimpleNamespace(returncode=0, stdout=recipient + "\\n")
            with patch("feclora.deployment.recipient_inventory_refresh._mounted_media_directory", return_value=str(media)), patch(
                "feclora.deployment.recipient_inventory_refresh.load_client_runtime_config", return_value=config
            ), patch("feclora.deployment.recipient_inventory_refresh.os.lstat", side_effect=lstat), patch(
                "feclora.deployment.recipient_inventory_refresh.subprocess.run",
                side_effect=mutate_media_after_identity_check,
            ):
                result = refresh_client_age_recipients({"inventory_path": str(source)})
            self.assertEqual(destination.read_text(encoding="ascii"), recipient + "\n")
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
            self.assertEqual(result["recipient_count"], 1)
            self.assertEqual(identity.read_text(encoding="ascii"), "private identity stays local")
            source.write_text("age1" + "b" * 40 + "\n", encoding="ascii")
            with patch("feclora.deployment.recipient_inventory_refresh._mounted_media_directory", return_value=str(media)), patch(
                "feclora.deployment.recipient_inventory_refresh.load_client_runtime_config", return_value=config
            ), patch("feclora.deployment.recipient_inventory_refresh.os.lstat", side_effect=lstat), patch(
                "feclora.deployment.recipient_inventory_refresh.subprocess.run",
                return_value=SimpleNamespace(returncode=0, stdout=recipient + "\n"),
            ):
                with self.assertRaisesRegex(RecipientInventoryError, "does not contain this Client"):
                    refresh_client_age_recipients({"inventory_path": str(source)})
            self.assertEqual(destination.read_text(encoding="ascii"), recipient + "\n")


if __name__ == "__main__":
    unittest.main()
