import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

from feclora.storage.systemd_credential_cli import build_parser, main
from feclora.storage.systemd_credential_store import CREDENTIAL_KINDS



@contextmanager
def _null_context():
    yield

class SystemdCredentialCliTests(unittest.TestCase):
    def test_cli_remove_refuses_credential_used_by_remote_repository(self):
        store = Mock()
        store.lifecycle_lock.return_value = _null_context()
        store._path.return_value = "/etc/credstore.encrypted/feclora/feclora-nas-ssh-key.cred"
        remote = Mock()
        remote.credential_is_referenced.return_value = True
        with patch("feclora.storage.systemd_credential_cli.SystemdCredentialStore", return_value=store):
            with patch("feclora.storage.repository_manager.RemoteRepositoryManager", return_value=remote):
                self.assertEqual(main(["remove", "--id", "nas", "--kind", "ssh-key"]), 1)
        store.remove.assert_not_called()

    def test_every_store_kind_is_accepted_for_put_and_remove(self):
        for kind in CREDENTIAL_KINDS:
            with self.subTest(kind=kind):
                put = build_parser().parse_args([
                    "put", "--id", "archive", "--kind", kind, "--source", "/root/credential",
                ])
                remove = build_parser().parse_args([
                    "remove", "--id", "archive", "--kind", kind,
                ])
                self.assertEqual(put.kind, kind)
                self.assertEqual(remove.kind, kind)


if __name__ == "__main__":
    unittest.main()
