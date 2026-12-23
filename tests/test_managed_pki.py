import os
import tempfile
import threading
import time
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from feclora.deployment.managed_pki import (
    PKIError, initialize_server_pki, renew_server_certificate, rotate_server_keypair,
)


class ManagedPKITests(unittest.TestCase):
    def test_concurrent_first_time_initialization_is_serialized(self):
        with tempfile.TemporaryDirectory() as root:
            active = 0
            maximum_active = 0
            guard = threading.Lock()

            def fake_run(argv, **kwargs):
                nonlocal active, maximum_active
                with guard:
                    active += 1
                    maximum_active = max(maximum_active, active)
                try:
                    time.sleep(0.02)
                    if argv[1:3] == ["req", "-x509"]:
                        ca_key = Path(argv[argv.index("-keyout") + 1])
                        ca_key.write_text("CA KEY", encoding="ascii")
                        ca_key.chmod(0o600)
                        Path(argv[argv.index("-out") + 1]).write_text("CA CERT", encoding="ascii")
                    elif argv[1:2] == ["req"]:
                        server_key = Path(argv[argv.index("-keyout") + 1])
                        server_key.write_text("SERVER KEY", encoding="ascii")
                        server_key.chmod(0o600)
                        Path(argv[argv.index("-out") + 1]).write_text("SERVER CSR", encoding="ascii")
                    elif argv[1:3] == ["x509", "-req"]:
                        Path(argv[argv.index("-out") + 1]).write_text("SERVER CERT", encoding="ascii")
                    return SimpleNamespace(returncode=0, stdout="verified", stderr="")
                finally:
                    with guard:
                        active -= 1

            results = []
            failures = []
            def initialize():
                try:
                    results.append(initialize_server_pki(root, runner=fake_run))
                except Exception as exc:
                    failures.append(exc)

            with (
                patch("feclora.deployment.managed_pki._root_only_directory", return_value=root),
                patch("feclora.deployment.managed_pki._regular_file"),
            ):
                threads = [threading.Thread(target=initialize) for _ in range(2)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=10)

            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(failures, [])
            self.assertEqual(len(results), 2)
            self.assertEqual(maximum_active, 1)
            for name in ("ca.key", "ca.crt", "server.key", "server.crt"):
                self.assertTrue((Path(root) / name).is_file())

    def test_initialization_rolls_back_published_files_after_install_failure(self):
        with tempfile.TemporaryDirectory() as root:
            def fake_run(argv, _runner=None):
                if argv[1:3] == ["req", "-x509"]:
                    Path(argv[argv.index("-keyout") + 1]).write_text("CA KEY", encoding="ascii")
                    Path(argv[argv.index("-out") + 1]).write_text("CA CERT", encoding="ascii")
                elif argv[1:2] == ["req"]:
                    Path(argv[argv.index("-keyout") + 1]).write_text("SERVER KEY", encoding="ascii")
                    Path(argv[argv.index("-out") + 1]).write_text("SERVER CSR", encoding="ascii")
                elif argv[1:3] == ["x509", "-req"]:
                    Path(argv[argv.index("-out") + 1]).write_text("SERVER CERT", encoding="ascii")
                return SimpleNamespace(returncode=0, stdout="verified", stderr="")

            real_replace = os.replace
            replace_calls = 0
            def fail_second_replace(source, destination):
                nonlocal replace_calls
                replace_calls += 1
                if replace_calls == 2:
                    raise OSError("simulated CA certificate installation failure")
                return real_replace(source, destination)

            with (
                patch("feclora.deployment.managed_pki._root_only_directory", return_value=root),
                patch("feclora.deployment.managed_pki._run", side_effect=fake_run),
                patch("feclora.deployment.managed_pki.os.replace", side_effect=fail_second_replace),
            ):
                with self.assertRaisesRegex(OSError, "simulated CA certificate installation failure"):
                    initialize_server_pki(root)

            for name in ("ca.key", "ca.crt", "server.key", "server.crt"):
                self.assertFalse((Path(root) / name).exists(), name)
            self.assertFalse((Path(root) / "ca.key.tmp").exists())
            self.assertFalse((Path(root) / "server.key.tmp").exists())

    def test_renewal_and_rotation_share_the_pki_lifecycle_lock(self):
        with tempfile.TemporaryDirectory() as root:
            active = 0
            maximum_active = 0
            guard = threading.Lock()
            failures = []

            def operation(*args, **kwargs):
                nonlocal active, maximum_active
                with guard:
                    active += 1
                    maximum_active = max(maximum_active, active)
                try:
                    time.sleep(0.03)
                    return {}
                finally:
                    with guard:
                        active -= 1

            def renew():
                try:
                    renew_server_certificate(root)
                except Exception as exc:
                    failures.append(exc)

            def rotate():
                try:
                    rotate_server_keypair(root)
                except Exception as exc:
                    failures.append(exc)

            with (
                patch("feclora.deployment.managed_pki._root_only_directory", return_value=root),
                patch("feclora.deployment.managed_pki._renew_server_certificate_locked", side_effect=operation),
                patch("feclora.deployment.managed_pki._rotate_server_keypair_locked", side_effect=operation),
            ):
                threads = [threading.Thread(target=renew), threading.Thread(target=rotate)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=10)

            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(failures, [])
            self.assertEqual(maximum_active, 1)

    def test_server_certificate_renewal_preserves_ca_and_private_key(self):
        with tempfile.TemporaryDirectory() as root:
            paths = {
                "ca.key": os.path.join(root, "ca.key"),
                "ca.crt": os.path.join(root, "ca.crt"),
                "server.key": os.path.join(root, "server.key"),
                "server.crt": os.path.join(root, "server.crt"),
            }
            for name, path in paths.items():
                with open(path, "w", encoding="ascii") as stream:
                    stream.write("existing " + name)
                os.chmod(path, 0o600 if name.endswith(".key") else 0o644)
            original_key = Path(paths["server.key"]).read_bytes()
            calls = []

            def fake_run(argv, _runner=None):
                calls.append(argv)
                if argv[1:3] == ["x509", "-in"] and argv[-1:] == ["-enddate"]:
                    return SimpleNamespace(stdout="notAfter=Jan  2 00:00:00 2030 GMT")
                if argv[1:3] == ["x509", "-in"] and argv[-3:] == ["-noout", "-ext", "subjectAltName"]:
                    return SimpleNamespace(stdout="X509v3 Subject Alternative Name:\n    URI:feclora-server\n")
                if argv[1:2] == ["req"] and "-out" in argv:
                    output = argv[argv.index("-out") + 1]
                    Path(output).write_text("new CSR", encoding="ascii")
                elif argv[1:3] == ["x509", "-req"]:
                    output = argv[argv.index("-out") + 1]
                    Path(output).write_text("renewed certificate", encoding="ascii")
                elif argv[1:3] == ["x509", "-in"] and "-pubkey" in argv:
                    return SimpleNamespace(stdout="PUBLIC KEY")
                elif argv[1:2] == ["pkey"]:
                    return SimpleNamespace(stdout="PUBLIC KEY")
                elif argv[1:3] == ["x509", "-in"] and "-fingerprint" in argv:
                    return SimpleNamespace(stdout="sha256 Fingerprint=" + "A" * 64)
                return SimpleNamespace(stdout="verified")

            with patch("feclora.deployment.managed_pki._root_only_directory", return_value=root), patch(
                "feclora.deployment.managed_pki._regular_file"
            ), patch("feclora.deployment.managed_pki._run", side_effect=fake_run):
                result = renew_server_certificate(root)
            self.assertEqual(Path(paths["server.crt"]).read_text(encoding="ascii"), "renewed certificate")
            self.assertEqual(Path(paths["server.key"]).read_bytes(), original_key)
            self.assertEqual(result["ca_fingerprint"], "a" * 64)
            self.assertTrue(any("-no_check_time" in command for command in calls))

    def test_server_keypair_rotation_replaces_key_and_certificate_but_preserves_ca(self):
        with tempfile.TemporaryDirectory() as root:
            paths = {
                "ca.key": os.path.join(root, "ca.key"),
                "ca.crt": os.path.join(root, "ca.crt"),
                "server.key": os.path.join(root, "server.key"),
                "server.crt": os.path.join(root, "server.crt"),
            }
            for name, path in paths.items():
                Path(path).write_text("old " + name, encoding="ascii")
                os.chmod(path, 0o600 if name.endswith(".key") else 0o644)
            original_ca_key = Path(paths["ca.key"]).read_bytes()
            original_ca_cert = Path(paths["ca.crt"]).read_bytes()
            original_server_key = Path(paths["server.key"]).read_bytes()
            calls = []

            def fake_run(argv, _runner=None):
                calls.append(argv)
                if argv[1:3] == ["x509", "-in"] and argv[-1:] == ["-enddate"]:
                    return SimpleNamespace(stdout="notAfter=Jan  2 00:00:00 2030 GMT")
                if argv[1:3] == ["genpkey", "-algorithm"]:
                    Path(argv[argv.index("-out") + 1]).write_text("new private key", encoding="ascii")
                elif argv[1:3] == ["req", "-new"]:
                    Path(argv[argv.index("-out") + 1]).write_text("new CSR", encoding="ascii")
                elif argv[1:3] == ["x509", "-req"]:
                    Path(argv[argv.index("-out") + 1]).write_text("new certificate", encoding="ascii")
                elif argv[1:3] == ["x509", "-in"] and argv[-3:] == ["-noout", "-ext", "subjectAltName"]:
                    return SimpleNamespace(stdout="X509v3 Subject Alternative Name:\n    URI:feclora-server\n")
                elif argv[1:3] == ["x509", "-in"] and "-pubkey" in argv:
                    return SimpleNamespace(stdout="NEW PUBLIC KEY")
                elif argv[1:2] == ["pkey"]:
                    return SimpleNamespace(stdout="NEW PUBLIC KEY")
                elif argv[1:3] == ["x509", "-in"] and "-fingerprint" in argv:
                    return SimpleNamespace(stdout="sha256 Fingerprint=" + "B" * 64)
                return SimpleNamespace(stdout="verified")

            with patch("feclora.deployment.managed_pki._root_only_directory", return_value=root), patch(
                "feclora.deployment.managed_pki._regular_file"
            ), patch("feclora.deployment.managed_pki._run", side_effect=fake_run):
                result = rotate_server_keypair(root)
            self.assertEqual(Path(paths["server.key"]).read_text(encoding="ascii"), "new private key")
            self.assertEqual(Path(paths["server.crt"]).read_text(encoding="ascii"), "new certificate")
            self.assertNotEqual(Path(paths["server.key"]).read_bytes(), original_server_key)
            self.assertEqual(Path(paths["ca.key"]).read_bytes(), original_ca_key)
            self.assertEqual(Path(paths["ca.crt"]).read_bytes(), original_ca_cert)
            self.assertEqual(os.stat(paths["server.key"]).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(paths["server.crt"]).st_mode & 0o777, 0o644)
            self.assertEqual(result["ca_fingerprint"], "b" * 64)
            self.assertTrue(result["key_rotated"])
            self.assertTrue(any(command[1:2] == ["genpkey"] for command in calls))

    def test_server_keypair_rotation_rejects_certificate_key_mismatch_before_install(self):
        with tempfile.TemporaryDirectory() as root:
            paths = {
                "ca.key": os.path.join(root, "ca.key"),
                "ca.crt": os.path.join(root, "ca.crt"),
                "server.key": os.path.join(root, "server.key"),
                "server.crt": os.path.join(root, "server.crt"),
            }
            for name, path in paths.items():
                Path(path).write_text("old " + name, encoding="ascii")
                os.chmod(path, 0o600 if name.endswith(".key") else 0o644)
            original_key = Path(paths["server.key"]).read_bytes()
            original_cert = Path(paths["server.crt"]).read_bytes()

            def fake_run(argv, _runner=None):
                if argv[1:3] == ["x509", "-in"] and argv[-1:] == ["-enddate"]:
                    return SimpleNamespace(stdout="notAfter=Jan  2 00:00:00 2030 GMT")
                if argv[1:3] == ["genpkey", "-algorithm"]:
                    Path(argv[argv.index("-out") + 1]).write_text("new private key", encoding="ascii")
                elif argv[1:3] == ["req", "-new"]:
                    Path(argv[argv.index("-out") + 1]).write_text("new CSR", encoding="ascii")
                elif argv[1:3] == ["x509", "-req"]:
                    Path(argv[argv.index("-out") + 1]).write_text("new certificate", encoding="ascii")
                elif argv[1:3] == ["x509", "-in"] and argv[-3:] == ["-noout", "-ext", "subjectAltName"]:
                    return SimpleNamespace(stdout="X509v3 Subject Alternative Name:\n    URI:feclora-server\n")
                elif argv[1:3] == ["x509", "-in"] and "-pubkey" in argv:
                    return SimpleNamespace(stdout="CERTIFICATE PUBLIC KEY")
                elif argv[1:2] == ["pkey"]:
                    return SimpleNamespace(stdout="DIFFERENT PRIVATE KEY")
                return SimpleNamespace(stdout="verified")

            with patch("feclora.deployment.managed_pki._root_only_directory", return_value=root), patch(
                "feclora.deployment.managed_pki._regular_file"
            ), patch("feclora.deployment.managed_pki._run", side_effect=fake_run):
                with self.assertRaisesRegex(PKIError, "does not match"):
                    rotate_server_keypair(root)
            self.assertEqual(Path(paths["server.key"]).read_bytes(), original_key)
            self.assertEqual(Path(paths["server.crt"]).read_bytes(), original_cert)

    def test_server_keypair_rotation_rolls_back_certificate_if_key_install_fails(self):
        with tempfile.TemporaryDirectory() as root:
            paths = {
                "ca.key": os.path.join(root, "ca.key"),
                "ca.crt": os.path.join(root, "ca.crt"),
                "server.key": os.path.join(root, "server.key"),
                "server.crt": os.path.join(root, "server.crt"),
            }
            for name, path in paths.items():
                Path(path).write_text("old " + name, encoding="ascii")
                os.chmod(path, 0o600 if name.endswith(".key") else 0o644)
            original_key = Path(paths["server.key"]).read_bytes()
            original_cert = Path(paths["server.crt"]).read_bytes()

            def fake_run(argv, _runner=None):
                if argv[1:3] == ["x509", "-in"] and argv[-1:] == ["-enddate"]:
                    return SimpleNamespace(stdout="notAfter=Jan  2 00:00:00 2030 GMT")
                if argv[1:3] == ["genpkey", "-algorithm"]:
                    Path(argv[argv.index("-out") + 1]).write_text("new private key", encoding="ascii")
                elif argv[1:3] == ["req", "-new"]:
                    Path(argv[argv.index("-out") + 1]).write_text("new CSR", encoding="ascii")
                elif argv[1:3] == ["x509", "-req"]:
                    Path(argv[argv.index("-out") + 1]).write_text("new certificate", encoding="ascii")
                elif argv[1:3] == ["x509", "-in"] and argv[-3:] == ["-noout", "-ext", "subjectAltName"]:
                    return SimpleNamespace(stdout="X509v3 Subject Alternative Name:\n    URI:feclora-server\n")
                elif argv[1:3] == ["x509", "-in"] and "-pubkey" in argv:
                    return SimpleNamespace(stdout="NEW PUBLIC KEY")
                elif argv[1:2] == ["pkey"]:
                    return SimpleNamespace(stdout="NEW PUBLIC KEY")
                return SimpleNamespace(stdout="verified")

            real_replace = os.replace
            replace_calls = 0

            def fail_second_replace(source, destination):
                nonlocal replace_calls
                replace_calls += 1
                if replace_calls == 2:
                    raise OSError("simulated private-key installation failure")
                return real_replace(source, destination)

            with patch("feclora.deployment.managed_pki._root_only_directory", return_value=root), patch(
                "feclora.deployment.managed_pki._regular_file"
            ), patch("feclora.deployment.managed_pki._run", side_effect=fake_run), patch(
                "feclora.deployment.managed_pki.os.replace", side_effect=fail_second_replace
            ):
                with self.assertRaisesRegex(OSError, "simulated private-key installation failure"):
                    rotate_server_keypair(root)
            self.assertEqual(Path(paths["server.key"]).read_bytes(), original_key)
            self.assertEqual(Path(paths["server.crt"]).read_bytes(), original_cert)




if __name__ == "__main__":
    unittest.main()
