import json
import os
import stat
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from feclora.deployment.bootstrap import ensure_server_deployment_config


class PlainTCPBootstrapTests(unittest.TestCase):
    def test_bootstrap_creates_server_config_without_generating_any_pki(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "etc" / "deployment-server.json"
            repository = root / "images"

            def ensure_directory(path, mode=0o700):
                os.makedirs(path, mode=mode, exist_ok=True)
                os.chmod(path, mode)
                return path

            with (
                patch("feclora.deployment.bootstrap.os.geteuid", return_value=0),
                patch("feclora.deployment.bootstrap._ensure_directory", side_effect=ensure_directory),
            ):
                created = ensure_server_deployment_config(
                    "192.0.2.10", config_path=str(config), repository=str(repository),
                )

            self.assertTrue(created)
            value = json.loads(config.read_text(encoding="utf-8"))
            self.assertEqual(value, {
                "schema_version": 2, "bind_address": "192.0.2.10",
                "port": 9443, "repository": str(repository),
            })
            self.assertFalse((root / "pki").exists())

    def test_existing_configuration_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "etc" / "deployment-server.json"
            config.parent.mkdir(mode=0o700)
            config.write_text('{"operator":"managed"}', encoding="utf-8")
            os.chmod(config, 0o600)
            with patch("feclora.deployment.bootstrap.os.geteuid", return_value=0), patch(
                "feclora.deployment.bootstrap._ensure_directory", side_effect=lambda path, _mode=0o700: path,
            ), patch(
                "feclora.deployment.bootstrap.os.lstat",
                return_value=SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=0),
            ):
                self.assertFalse(ensure_server_deployment_config(
                    "192.0.2.10", config_path=str(config),
                    repository=str(root / "images"),
                ))
            self.assertEqual(config.read_text(encoding="utf-8"), '{"operator":"managed"}')


if __name__ == "__main__":
    unittest.main()
