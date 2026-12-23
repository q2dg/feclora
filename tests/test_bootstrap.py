import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from feclora.deployment.bootstrap import BootstrapError, ensure_server_deployment_config


class OptionalImageSecurityBootstrapTests(unittest.TestCase):

    def test_age_identity_generation_failure_does_not_publish_partial_pair(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pki = root / "pki"
            pki.mkdir()
            config = root / "etc" / "deployment-server.json"
            repository = root / "images"
            calls = []

            def ensure_directory(path, mode=0o700):
                os.makedirs(path, mode=mode, exist_ok=True)
                os.chmod(path, mode)
                return path

            def runner(argv, **kwargs):
                calls.append(argv)
                if argv[1] == "-o":
                    Path(argv[-1]).write_text("AGE-SECRET-KEY-TEST", encoding="ascii")
                    os.chmod(argv[-1], 0o600)
                    return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()
                return type("Result", (), {"returncode": 1, "stdout": "", "stderr": ""})()

            original_lstat = os.lstat
            def root_owned_staged_identity(path, *args, **kwargs):
                info = original_lstat(path, *args, **kwargs)
                if (not args and not kwargs
                        and Path(path).name == "server.age"
                        and Path(path).parent.name.startswith(".feclora-age-bootstrap-")):
                    return SimpleNamespace(st_mode=info.st_mode, st_uid=0)
                return info

            tls = {
                "ca_file": str(pki / "ca.crt"),
                "server_certificate": str(pki / "server.crt"),
                "server_key": str(pki / "server.key"),
            }
            with (
                patch("feclora.deployment.bootstrap.os.geteuid", return_value=0),
                patch("feclora.deployment.bootstrap._ensure_directory", side_effect=ensure_directory),
                patch("feclora.deployment.bootstrap.initialize_server_pki", return_value=tls),
                patch("feclora.deployment.bootstrap.shutil.which", return_value="/usr/bin/age-keygen"),
                patch("feclora.deployment.bootstrap.os.lstat", side_effect=root_owned_staged_identity),
            ):
                with self.assertRaisesRegex(BootstrapError, "valid Server recipient"):
                    ensure_server_deployment_config(
                        "192.0.2.10", config_path=str(config), pki_directory=str(pki),
                        repository=str(repository), runner=runner,
                    )

            self.assertFalse((pki / "server.age").exists())
            self.assertFalse((pki / "age-recipients.txt").exists())
            self.assertFalse(config.exists())
            self.assertEqual(len(calls), 2)

    def test_tls_bootstrap_succeeds_without_age_encryption(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pki = root / "pki"
            pki.mkdir()
            config = root / "etc" / "deployment-server.json"
            repository = root / "images"

            def ensure_directory(path, mode=0o700):
                os.makedirs(path, mode=mode, exist_ok=True)
                os.chmod(path, mode)
                return path

            tls = {
                "ca_file": str(pki / "ca.crt"),
                "server_certificate": str(pki / "server.crt"),
                "server_key": str(pki / "server.key"),
            }
            with (
                patch("feclora.deployment.bootstrap.os.geteuid", return_value=0),
                patch("feclora.deployment.bootstrap._ensure_directory", side_effect=ensure_directory),
                patch("feclora.deployment.bootstrap.initialize_server_pki", return_value=tls),
                patch("feclora.deployment.bootstrap.shutil.which", return_value=None),
            ):
                created = ensure_server_deployment_config(
                    "192.0.2.10",
                    config_path=str(config),
                    pki_directory=str(pki),
                    repository=str(repository),
                    runner=lambda *args, **kwargs: self.fail("optional tools must not be invoked"),
                )

            self.assertTrue(created)
            json.loads(config.read_text(encoding="utf-8"))
            self.assertFalse((pki / "server.age").exists())
            self.assertFalse((pki / "age-recipients.txt").exists())


if __name__ == "__main__":
    unittest.main()
