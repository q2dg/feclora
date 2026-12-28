import json
import os
import stat
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from feclora.deployment.runtime_config import RuntimeConfigError, load_client_runtime_config, load_server_runtime_config


def fake_lstat(path):
    mode = stat.S_IFDIR | 0o700 if path == "/repo" else stat.S_IFREG | 0o600
    return SimpleNamespace(st_mode=mode, st_uid=0)


class RuntimeConfigTests(unittest.TestCase):
    def write_config(self, directory, value):
        path = os.path.join(directory, "config.json")
        with open(path, "w", encoding="utf-8") as stream:
            json.dump(value, stream)
        return path

    def server_config(self):
        return {
            "schema_version": 2, "bind_address": "192.0.2.2",
            "port": 9443, "repository": "/repo",
        }

    def client_config(self):
        return {
            "schema_version": 2, "host": "192.0.2.2", "port": 9443,
            "mac_address": "52:54:00:12:34:56", "repository": "/repo",
        }

    def test_loads_server_configuration_without_certificate_material(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_config(directory, self.server_config())
            with patch("feclora.deployment.runtime_config.os.lstat", side_effect=fake_lstat):
                config = load_server_runtime_config(path)
        self.assertEqual(config.bind_address, "192.0.2.2")
        self.assertEqual(config.port, 9443)
        self.assertEqual(config.repository, "/repo")
        self.assertFalse(hasattr(config, "ca_file"))

    def test_loads_client_configuration_without_server_trust_material(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_config(directory, self.client_config())
            with patch("feclora.deployment.runtime_config.os.lstat", side_effect=fake_lstat):
                config = load_client_runtime_config(path)
        self.assertEqual(config.host, "192.0.2.2")
        self.assertEqual(config.mac_address, "52:54:00:12:34:56")
        self.assertFalse(hasattr(config, "server_identity"))

    def test_rejects_non_ipv4_or_unspecified_server_bind(self):
        payload = self.server_config()
        payload["bind_address"] = "0.0.0.0"
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_config(directory, payload)
            with patch("feclora.deployment.runtime_config.os.lstat", side_effect=fake_lstat):
                with self.assertRaisesRegex(RuntimeConfigError, "concrete unicast"):
                    load_server_runtime_config(path)

    def test_rejects_legacy_tls_configuration_instead_of_silently_accepting_it(self):
        payload = self.server_config()
        payload.update({
            "schema_version": 1, "local_identity": "URI:feclora-server",
            "ca_file": "/pki/ca.crt", "certificate_file": "/pki/server.crt",
            "private_key_file": "/pki/server.key",
        })
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_config(directory, payload)
            with patch("feclora.deployment.runtime_config.os.lstat", side_effect=fake_lstat):
                with self.assertRaisesRegex(RuntimeConfigError, "without TLS fields"):
                    load_server_runtime_config(path)

    def test_rejects_world_accessible_configuration(self):
        payload = self.client_config()
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_config(directory, payload)
            def unsafe_lstat(_path):
                return SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0)
            with patch("feclora.deployment.runtime_config.os.lstat", side_effect=unsafe_lstat):
                with self.assertRaisesRegex(RuntimeConfigError, "group or other users"):
                    load_client_runtime_config(path)


if __name__ == "__main__":
    unittest.main()
