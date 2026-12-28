import socket
import unittest
from unittest.mock import patch

from feclora.network.connection import accept_tcp, connect_tcp


class TCPConnectionTests(unittest.TestCase):
    def test_accept_tcp_sets_only_an_io_timeout(self):
        left, right = socket.socketpair()
        try:
            self.assertIs(accept_tcp(left, io_timeout=7), left)
            self.assertEqual(left.gettimeout(), 7)
        finally:
            left.close()
            right.close()

    def test_connect_tcp_returns_plain_socket_without_tls_wrapping(self):
        class FakeSocket:
            def __init__(self):
                self.timeout = None
                self.closed = False

            def settimeout(self, value):
                self.timeout = value

            def close(self):
                self.closed = True

        connection = FakeSocket()
        with patch("feclora.network.connection.socket.create_connection", return_value=connection) as create:
            result = connect_tcp("192.0.2.10", 9443, timeout=5, io_timeout=19)
        self.assertIs(result, connection)
        self.assertEqual(connection.timeout, 19)
        self.assertEqual(create.call_args.args[0], ("192.0.2.10", 9443))
        self.assertNotIn("context", create.call_args.kwargs)

    def test_connect_tcp_rejects_invalid_port_before_opening_socket(self):
        with patch("feclora.network.connection.socket.create_connection") as create:
            with self.assertRaisesRegex(ValueError, "port"):
                connect_tcp("192.0.2.10", 0)
        create.assert_not_called()


if __name__ == "__main__":
    unittest.main()
