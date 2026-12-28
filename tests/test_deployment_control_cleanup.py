import threading
import unittest
from unittest.mock import patch

from feclora.deployment.control import DeploymentControlError, DeploymentControlServer


class AcceptedSocket:
    def settimeout(self, _value):
        pass

    def close(self):
        raise OSError("TCP socket already closed")


class AcceptedRawSocket:
    def settimeout(self, _value):
        pass

    def close(self):
        pass


class TCPConnectionCleanupTests(unittest.TestCase):
    def test_connection_close_failure_does_not_mask_protocol_error_or_leak_pending_socket(self):
        accepted = AcceptedRawSocket()
        connection = AcceptedSocket()
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server._lock = threading.RLock()
        server._pending_sockets = set()
        server._stop_event = threading.Event()
                listener = type(
            "Listener", (),
            {"accept": lambda _self: (accepted, ("192.0.2.10", 40000))},
        )()

        with (
            patch("feclora.deployment.control.accept_tcp", return_value=connection),
            patch(
                "feclora.deployment.control.receive_control_message",
                side_effect=DeploymentControlError("malformed hello"),
            ),
        ):
            with self.assertRaisesRegex(DeploymentControlError, "malformed hello"):
                server.accept_ready_client(listener)

        self.assertEqual(server._pending_sockets, set())


    def test_accepted_socket_close_failure_does_not_mask_connection_setup_error(self):
        class AcceptedCloseFailureSocket:
            def settimeout(self, _value):
                pass

            def close(self):
                raise OSError("accepted socket already closed")

        accepted = AcceptedCloseFailureSocket()
        server = DeploymentControlServer.__new__(DeploymentControlServer)
        server._lock = threading.RLock()
        server._pending_sockets = set()
        server._stop_event = threading.Event()
                listener = type(
            "Listener", (),
            {"accept": lambda _self: (accepted, ("192.0.2.10", 40000))},
        )()

        with patch(
            "feclora.deployment.control.accept_tcp",
            side_effect=DeploymentControlError("TCP connection setup failed"),
        ):
            with self.assertRaisesRegex(DeploymentControlError, "TCP connection setup failed"):
                server.accept_ready_client(listener)

        self.assertEqual(server._pending_sockets, set())


if __name__ == "__main__":
    unittest.main()
