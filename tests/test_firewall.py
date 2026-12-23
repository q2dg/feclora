import subprocess
import unittest

from feclora.network.firewall import PXEFirewall, PXEFirewallError


class FirewallTests(unittest.TestCase):
    def test_uses_a_temporary_zone_bound_only_to_the_selected_interface(self):
        calls = []
        zones = {"work", "public"}
        current = {"enp1s0": "work", "enp2s0": "work"}
        def runner(argv, **kwargs):
            calls.append(argv)
            args = argv[1:]
            if args == ["--state"]:
                return subprocess.CompletedProcess(argv, 0, "running\n", "")
            if args and args[0].startswith("--get-zone-of-interface="):
                interface = args[0].split("=", 1)[1]
                return subprocess.CompletedProcess(argv, 0, current.get(interface, "public") + "\n", "")
            if args == ["--get-default-zone"]:
                return subprocess.CompletedProcess(argv, 0, "public\n", "")
            if args and args[0].startswith("--zone=work") and args[1] == "--list-interfaces":
                return subprocess.CompletedProcess(argv, 0, ("enp1s0 enp2s0" if current["enp1s0"] == "work" else "enp2s0") + "\n", "")
            if args and args[0].startswith("--new-zone="):
                zones.add(args[0].split("=", 1)[1])
                return subprocess.CompletedProcess(argv, 0, "", "")
            if len(args) > 1 and args[1].startswith("--add-interface="):
                current[args[1].split("=", 1)[1]] = args[0].split("=", 1)[1]
                return subprocess.CompletedProcess(argv, 0, "", "")
            if len(args) > 1 and args[1].startswith("--remove-interface="):
                current[args[1].split("=", 1)[1]] = "public"
                return subprocess.CompletedProcess(argv, 0, "", "")
            if len(args) > 1 and args[1] == "--add-service=tftp":
                return subprocess.CompletedProcess(argv, 0, "", "")
            if len(args) > 1 and args[1].startswith("--add-port="):
                return subprocess.CompletedProcess(argv, 0, "", "")
            if args and args[0].startswith("--zone=work") and args[1].startswith("--add-interface="):
                current[args[1].split("=", 1)[1]] = "work"
                return subprocess.CompletedProcess(argv, 0, "", "")
            if args == ["--get-zones"]:
                return subprocess.CompletedProcess(argv, 0, " ".join(sorted(zones)), "")
            if args and args[0].startswith("--delete-zone="):
                zones.discard(args[0].split("=", 1)[1])
                return subprocess.CompletedProcess(argv, 0, "", "")
            return subprocess.CompletedProcess(argv, 0, "", "")

        firewall = PXEFirewall(executable="/usr/bin/firewall-cmd", runner=runner)
        firewall.open("enp1s0", ["67/udp", "4011/udp", "8080/tcp"])
        temp_zone = current["enp1s0"]
        self.assertTrue(temp_zone.startswith("feclora-pxe-"))
        self.assertEqual(current["enp2s0"], "work")
        self.assertTrue(any("--add-service=tftp" in call for call in calls))
        firewall.close("enp1s0")
        self.assertEqual(current["enp1s0"], "work")
        self.assertNotIn(temp_zone, zones)
        self.assertTrue(any("--zone=work" in call and "--add-interface=enp1s0" in call for call in calls))

    def test_close_preserves_interface_moved_to_another_zone(self):
        firewall = PXEFirewall(executable="/usr/bin/firewall-cmd")
        firewall._opened["enp1s0"] = {
            "zone": "feclora-pxe-1234abcd",
            "restore_zone": "work",
            "interface_added": True,
            "ports": ["67/udp"],
        }
        firewall._current_zone = lambda interface: "external"
        calls = []

        def call(args, *, check=True):
            calls.append(args)
            if args == ["--get-zones"]:
                return subprocess.CompletedProcess(args, 0, "external work feclora-pxe-1234abcd", "")
            return subprocess.CompletedProcess(args, 0, "", "")

        firewall._call = call
        firewall.close("enp1s0")

        self.assertNotIn(
            ["--zone=work", "--add-interface=enp1s0"],
            calls,
        )
        self.assertNotIn("enp1s0", firewall._opened)

    def test_rolls_back_temporary_zone_after_port_failure(self):
        calls = []
        zones = {"public"}
        current = {"enp1s0": "public"}
        def runner(argv, **kwargs):
            calls.append(argv)
            args = argv[1:]
            if args == ["--state"]:
                return subprocess.CompletedProcess(argv, 0, "running\n", "")
            if args and args[0].startswith("--get-zone-of-interface="):
                return subprocess.CompletedProcess(argv, 0, current["enp1s0"] + "\n", "")
            if args == ["--get-default-zone"]:
                return subprocess.CompletedProcess(argv, 0, "public\n", "")
            if args and args[0].startswith("--zone=public") and args[1] == "--list-interfaces":
                return subprocess.CompletedProcess(argv, 0, "enp2s0\n", "")
            if args and args[0].startswith("--new-zone="):
                zones.add(args[0].split("=", 1)[1])
                return subprocess.CompletedProcess(argv, 0, "", "")
            if len(args) > 1 and args[1].startswith("--add-interface="):
                current["enp1s0"] = args[0].split("=", 1)[1]
                return subprocess.CompletedProcess(argv, 0, "", "")
            if len(args) > 1 and args[1].startswith("--remove-interface="):
                current["enp1s0"] = "public"
                return subprocess.CompletedProcess(argv, 0, "", "")
            if len(args) > 1 and args[1] == "--add-service=tftp":
                return subprocess.CompletedProcess(argv, 0, "", "")
            if len(args) > 1 and args[1] == "--add-port=4011/udp":
                return subprocess.CompletedProcess(argv, 1, "", "denied")
            if args == ["--get-zones"]:
                return subprocess.CompletedProcess(argv, 0, " ".join(sorted(zones)), "")
            if args and args[0].startswith("--delete-zone="):
                zones.discard(args[0].split("=", 1)[1])
                return subprocess.CompletedProcess(argv, 0, "", "")
            return subprocess.CompletedProcess(argv, 0, "", "")
        firewall = PXEFirewall(executable="/usr/bin/firewall-cmd", runner=runner)
        with self.assertRaises(PXEFirewallError):
            firewall.open("enp1s0", ["67/udp", "4011/udp"])
        self.assertEqual(current["enp1s0"], "public")
        self.assertEqual(zones, {"public"})


    def test_add_and_remove_multicast_ports_preserves_existing_pxe_ports(self):
        firewall = PXEFirewall(executable="/usr/bin/firewall-cmd")
        firewall._opened["enp1s0"] = {
            "zone": "feclora-pxe-test",
            "restore_zone": "work",
            "interface_added": True,
            "ports": ["67/udp", "8080/tcp"],
        }
        calls = []
        firewall._current_zone = lambda interface: "feclora-pxe-test"
        def call(args, *, check=True):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")
        firewall._call = call
        added = firewall.add_ports("enp1s0", ["9000/udp", "9001/udp"])
        self.assertEqual(added, ("9000/udp", "9001/udp"))
        firewall.remove_ports("enp1s0", added)
        self.assertEqual(
            firewall._opened["enp1s0"]["ports"], ["67/udp", "8080/tcp"],
        )
        self.assertTrue(any("--add-port=9000/udp" in call for call in calls))
        self.assertTrue(any("--remove-port=9001/udp" in call for call in calls))

    def test_add_and_remove_igmp_preserves_existing_pxe_rules(self):
        firewall = PXEFirewall(executable="/usr/bin/firewall-cmd")
        firewall._opened["enp1s0"] = {
            "zone": "feclora-pxe-test",
            "restore_zone": "work",
            "interface_added": True,
            "ports": ["67/udp", "8080/tcp"],
        }
        calls = []
        firewall._current_zone = lambda interface: "feclora-pxe-test"
        def call(args, *, check=True):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")
        firewall._call = call
        added = firewall.add_protocols("enp1s0", ["igmp"])
        self.assertEqual(added, ("igmp",))
        firewall.remove_protocols("enp1s0", added)
        self.assertEqual(firewall._opened["enp1s0"]["protocols"], [])
        self.assertEqual(firewall._opened["enp1s0"]["ports"], ["67/udp", "8080/tcp"])
        self.assertTrue(any("--add-protocol=igmp" in call for call in calls))
        self.assertTrue(any("--remove-protocol=igmp" in call for call in calls))

    def test_rejects_invalid_port_and_interface(self):
        firewall = PXEFirewall(executable="/usr/bin/firewall-cmd", runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, "running\\n", ""))
        with self.assertRaises(PXEFirewallError):
            firewall.open("any", ["67/udp"])
        with self.assertRaises(PXEFirewallError):
            firewall.open("enp1s0", ["99999/tcp"])

    def test_export_and_adopt_preserves_multicast_protocol_state(self):
        firewall = PXEFirewall(executable="/usr/bin/firewall-cmd")
        firewall._opened["enp1s0"] = {
            "zone": "feclora-pxe-1234abcd",
            "restore_zone": "work",
            "interface_added": True,
            "ports": ["9443/tcp", "9000/udp"],
            "protocols": ["igmp"],
        }
        firewall._current_zone = lambda interface: "feclora-pxe-1234abcd"
        state = firewall.export_state("enp1s0")
        self.assertEqual(state["protocols"], ["igmp"])

        recovered = PXEFirewall(executable="/usr/bin/firewall-cmd")
        recovered._current_zone = lambda interface: "feclora-pxe-1234abcd"
        recovered.adopt("enp1s0", state)
        self.assertEqual(recovered.export_state("enp1s0"), state)

    def test_multicast_rule_changes_notify_persistent_state_observer(self):
        firewall = PXEFirewall(executable="/usr/bin/firewall-cmd")
        firewall._opened["enp1s0"] = {
            "zone": "feclora-pxe-test",
            "restore_zone": "work",
            "interface_added": True,
            "ports": ["67/udp"],
        }
        firewall._current_zone = lambda interface: "feclora-pxe-test"
        firewall._call = lambda args, check=True: subprocess.CompletedProcess(args, 0, "", "")
        changed = []
        firewall.on_change = changed.append
        added = firewall.add_protocols("enp1s0", ["igmp"])
        firewall.remove_protocols("enp1s0", added)
        self.assertEqual(changed, ["enp1s0", "enp1s0"])


    def test_failed_port_rollback_retains_rule_ownership(self):
        firewall = PXEFirewall(executable="/usr/bin/firewall-cmd")
        firewall._opened["enp1s0"] = {
            "zone": "feclora-pxe-test", "restore_zone": "work",
            "interface_added": True, "ports": [],
        }
        firewall._current_zone = lambda interface: "feclora-pxe-test"
        changed = []
        firewall.on_change = lambda interface: changed.append(
            list(firewall._opened[interface]["ports"])
        )

        def call(args, *, check=True):
            if args[-1] == "--add-port=9001/udp":
                if check:
                    raise PXEFirewallError("add denied")
                return subprocess.CompletedProcess(args, 1, "", "add denied")
            if args[-1] == "--remove-port=9000/udp":
                return subprocess.CompletedProcess(args, 1, "", "remove denied")
            return subprocess.CompletedProcess(args, 0, "", "")

        firewall._call = call
        with self.assertRaisesRegex(PXEFirewallError, "rollback incomplete.*9000/udp"):
            firewall.add_ports("enp1s0", ["9000/udp", "9001/udp"])
        self.assertEqual(firewall._opened["enp1s0"]["ports"], ["9000/udp"])
        self.assertEqual(changed, [["9000/udp"]])

    def test_failed_protocol_rollback_retains_rule_ownership(self):
        firewall = PXEFirewall(executable="/usr/bin/firewall-cmd")
        firewall._opened["enp1s0"] = {
            "zone": "feclora-pxe-test", "restore_zone": "work",
            "interface_added": True, "ports": [], "protocols": [],
        }
        firewall._current_zone = lambda interface: "feclora-pxe-test"
        changed = []
        firewall.on_change = lambda interface: changed.append(
            list(firewall._opened[interface]["protocols"])
        )

        def call(args, *, check=True):
            if args[-1] == "--add-protocol=igmp" and not any(
                item[-1] == "--add-protocol=icmp" for item in calls
            ):
                calls.append(args)
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[-1] == "--add-protocol=icmp":
                calls.append(args)
                if check:
                    raise PXEFirewallError("add denied")
                return subprocess.CompletedProcess(args, 1, "", "add denied")
            if args[-1] == "--remove-protocol=igmp":
                return subprocess.CompletedProcess(args, 1, "", "remove denied")
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        calls = []
        firewall._call = call
        with self.assertRaisesRegex(PXEFirewallError, "rollback incomplete.*igmp"):
            firewall.add_protocols("enp1s0", ["igmp", "icmp"])
        self.assertEqual(firewall._opened["enp1s0"]["protocols"], ["igmp"])
        self.assertEqual(changed, [["igmp"]])


if __name__ == "__main__":
    unittest.main()
