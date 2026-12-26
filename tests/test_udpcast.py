import unittest
from unittest.mock import Mock, patch

from feclora.network.udpcast import (
    UDPcastConfig, UDPcastError, build_receiver_argv, build_sender_argv,
    multicast_firewall_scope,
)


class UDPcastRestoreTests(unittest.TestCase):
    def setUp(self):
        self.config = UDPcastConfig(
            interface="enp1s0", data_group="239.192.12.20",
            rendezvous_group="239.192.12.21", portbase=12000,
            ttl=1, max_bitrate="100m", min_receivers=1,
        )

    def test_sender_and_receiver_commands_are_argument_vectors(self):
        sender = build_sender_argv("/usr/bin/udp-sender", "/stage/image.raw", self.config)
        receiver = build_receiver_argv("/usr/bin/udp-receiver", "/stage/received.raw", self.config)
        self.assertEqual(sender[0], "/usr/bin/udp-sender")
        self.assertIn("--mcast-data-address", sender)
        self.assertIn("239.192.12.20", sender)
        self.assertIn("--file", receiver)
        self.assertIn("/stage/received.raw", receiver)
        self.assertNotIn("--min-receivers", receiver)

    def test_multicast_firewall_scope_opens_and_closes_only_required_ports(self):
        firewall = Mock()
        firewall.is_open.return_value = False
        with multicast_firewall_scope(firewall, "enp1s0", 12000, extra_udp_ports=(12002,)):
            firewall.open.assert_called_once_with(
                "enp1s0", ["12000/udp", "12001/udp", "12002/udp"], include_tftp=False,
            )
            firewall.add_protocols.assert_called_once_with("enp1s0", ["igmp"])
        firewall.close.assert_called_once_with("enp1s0")

    def test_multicast_firewall_scope_requires_firewall_manager(self):
        with self.assertRaisesRegex(UDPcastError, "firewalld manager"):
            with multicast_firewall_scope(None, "enp1s0", 12000):
                pass


if __name__ == "__main__":
    unittest.main()
