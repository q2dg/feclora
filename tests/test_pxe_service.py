import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from feclora.network.pxe_config import PXENetworkConfig
from feclora.network.pxe_service import PXEServiceError, PXEServiceManager


def config():
    return PXENetworkConfig(
        interface="enp1s0", address="192.0.2.10", prefix_length=24,
        mode="proxy", tftp_root="/srv/feclora/tftp",
        bios_boot_file="undionly.kpxe", uefi_boot_file="ipxe-snponly-x86_64.efi",
        http_root="/srv/feclora/http",
    )


class FakeFirewall:
    def __init__(self):
        self.opened = []
        self.closed = []
        self.fail_adopt = False
    def open(self, interface, ports):
        self.opened.append((interface, list(ports)))
    def close(self, interface):
        self.closed.append(interface)
    def export_state(self, interface):
        return {"zone": "feclora-pxe-a1b2c3d4", "restore_zone": "public", "ports": ["67/udp", "4011/udp", "8080/tcp"]}
    def adopt(self, interface, state):
        self.adopted = (interface, state)
        if self.fail_adopt:
            raise RuntimeError("interface zone changed")


class PxeServiceTests(unittest.TestCase):
    def test_rejects_retired_schema_v1_runtime_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = {
                "schema_version": 1, "interface": "enp1s0",
                "dnsmasq_unit": "feclora-dnsmasq-a1b2c3d4e5f6",
                "caddy_unit": "feclora-caddy-a1b2c3d4e5f6",
                "firewall": {"zone": "public", "ports": []},
            }
            path = Path(tmp) / "active.json"
            path.write_text(json.dumps(state), encoding="utf-8")
            path.chmod(0o600)
            manager = PXEServiceManager(tmp, firewall=FakeFirewall())
            with self.assertRaisesRegex(PXEServiceError, "unsupported schema"):
                manager.status()
    def test_preflight_failure_does_not_stage_boot_assets(self):
        calls = []
        def preflight(_config):
            calls.append("preflight")
            raise PXEServiceError("interface is not ready")
        def stage(_config):
            calls.append("stage")
        with tempfile.TemporaryDirectory() as tmp:
            manager = PXEServiceManager(
                tmp, preflight=preflight, firewall=FakeFirewall(),
                boot_stager=stage,
            )
            with self.assertRaisesRegex(PXEServiceError, "interface is not ready"):
                manager.start(config())
        self.assertEqual(calls, ["preflight"])
        self.assertFalse((Path(tmp) / "active.json").exists())

    def test_successful_start_preflights_before_staging(self):
        calls = []
        def runner(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 0, "", "")
        with tempfile.TemporaryDirectory() as tmp:
            manager = PXEServiceManager(
                tmp, runner=runner,
                preflight=lambda _config: calls.append("preflight"),
                firewall=FakeFirewall(),
                boot_stager=lambda _config: calls.append("stage"),
            )
            manager.start(config())
            self.assertEqual(calls, ["preflight", "stage"])
            manager.stop()
    def test_rolls_back_if_pre_dhcp_answer_publication_fails(self):
        calls = []
        def runner(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        with tempfile.TemporaryDirectory() as tmp:
            firewall = FakeFirewall()
            manager = PXEServiceManager(
                tmp, runner=runner, preflight=lambda _config: None,
                firewall=firewall, boot_stager=lambda _config: None,
            )
            with self.assertRaisesRegex(PXEServiceError, "pre-DHCP unattended answer publication failed"):
                manager.start(config(), before_dhcp_start=lambda: (_ for _ in ()).throw(RuntimeError("bad sidecar")))
            self.assertFalse(any(
                argv[0].endswith("systemd-run") and any(arg.startswith("--unit=feclora-dnsmasq-") for arg in argv)
                for argv in calls
            ))
            self.assertEqual(firewall.closed, ["enp1s0"])

    def test_publishes_answer_before_dhcp_starts(self):
        calls = []
        def runner(argv, **kwargs):
            if argv[0].endswith("systemd-run"):
                unit = next((arg for arg in argv if arg.startswith("--unit=")), "")
                calls.append(unit)
            return subprocess.CompletedProcess(argv, 0, "", "")
        with tempfile.TemporaryDirectory() as tmp:
            manager = PXEServiceManager(
                tmp, runner=runner, preflight=lambda _config: None,
                firewall=FakeFirewall(), boot_stager=lambda _config: None,
            )
            manager.start(config(), before_dhcp_start=lambda: calls.append("publish-answer"))
            self.assertLess(calls.index("publish-answer"), next(
                index for index, value in enumerate(calls) if value.startswith("--unit=feclora-dnsmasq-")
            ))
            manager.stop()

    def test_starts_transient_dnsmasq_admission_and_caddy_units(self):
        calls = []
        def runner(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        with tempfile.TemporaryDirectory() as tmp:
            firewall = FakeFirewall()
            manager = PXEServiceManager(tmp, runner=runner, preflight=lambda _config: None, firewall=firewall, boot_stager=lambda _config: None)
            manager.start(config())
            starts = [call for call in calls if call[0].endswith("systemd-run")]
            self.assertEqual(len(starts), 3)
            self.assertTrue(any(arg.startswith("--unit=feclora-pxe-admission-") for arg in starts[0]))
            self.assertIn("/usr/bin/caddy", starts[1])
            self.assertIn("--config", starts[1])
            self.assertTrue(any(arg.startswith("--unit=feclora-caddy-") for arg in starts[1]))
            self.assertIn("--setenv=PYTHONPATH=/usr/share/feclora/python", starts[0])
            self.assertIn("/usr/bin/python3", starts[0])
            self.assertIn("feclora.network.pxe_admission", starts[0])
            self.assertIn("--inactive", starts[0])
            self.assertTrue(any(arg.startswith("--unit=feclora-dnsmasq-") for arg in starts[2]))
            self.assertIn("/usr/sbin/dnsmasq", starts[2])
            self.assertEqual((Path(tmp) / "dnsmasq.conf").stat().st_mode & 0o777, 0o600)
            self.assertEqual((Path(tmp) / "Caddyfile").stat().st_mode & 0o777, 0o644)
            self.assertNotIn("enable", " ".join(calls[0]))
            self.assertEqual(firewall.opened[0][0], "enp1s0")
            manager.stop()
            self.assertEqual(firewall.closed, ["enp1s0"])

    def test_existing_active_profile_is_rejected_before_boot_staging(self):
        calls = []
        def runner(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 0, "", "")
        with tempfile.TemporaryDirectory() as tmp:
            first = PXEServiceManager(
                tmp, runner=runner, preflight=lambda _config: None,
                firewall=FakeFirewall(), boot_stager=lambda _config: calls.append("first-stage"),
            )
            first.start(config())
            calls.clear()
            second = PXEServiceManager(
                tmp, runner=runner,
                preflight=lambda _config: calls.append("preflight"),
                firewall=FakeFirewall(), boot_stager=lambda _config: calls.append("stage"),
            )
            with self.assertRaisesRegex(PXEServiceError, "already have a persisted active profile"):
                second.start(config())
            self.assertEqual(calls, [])
            first.stop()

    def test_rolls_back_when_caddy_start_fails(self):
        calls = []
        def runner(argv, **kwargs):
            calls.append(argv)
            if argv[0].endswith("systemd-run") and any(arg.startswith("--unit=feclora-caddy-") for arg in argv):
                raise subprocess.CalledProcessError(1, argv, stderr="Caddy failed")
            return subprocess.CompletedProcess(argv, 0, "", "")
        with tempfile.TemporaryDirectory() as tmp:
            firewall = FakeFirewall()
            manager = PXEServiceManager(tmp, runner=runner, preflight=lambda _config: None, firewall=firewall, boot_stager=lambda _config: None)
            with self.assertRaises(PXEServiceError):
                manager.start(config())
        self.assertTrue(any(argv[:2] == ["/usr/bin/systemctl", "stop"] for argv in calls))
        self.assertEqual(firewall.closed, ["enp1s0"])


    def test_fresh_manager_can_stop_services_started_by_another_api_process(self):
        calls = []
        def runner(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        with tempfile.TemporaryDirectory() as tmp:
            firewall1 = FakeFirewall()
            first = PXEServiceManager(tmp, runner=runner, preflight=lambda _config: None,
                                      firewall=firewall1, boot_stager=lambda _config: None)
            first.start(config())
            firewall2 = FakeFirewall()
            second = PXEServiceManager(tmp, runner=runner, preflight=lambda _config: None,
                                       firewall=firewall2, boot_stager=lambda _config: None)
            second.stop()
            self.assertEqual(firewall2.adopted[0], "enp1s0")
            self.assertEqual(firewall2.closed, ["enp1s0"])
            self.assertFalse((Path(tmp) / "active.json").exists())

    def test_stops_daemons_when_firewall_zone_cannot_be_recovered(self):
        calls = []
        def runner(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        with tempfile.TemporaryDirectory() as tmp:
            first = PXEServiceManager(tmp, runner=runner, preflight=lambda _config: None,
                                      firewall=FakeFirewall(), boot_stager=lambda _config: None)
            first.start(config())
            firewall = FakeFirewall()
            firewall.fail_adopt = True
            second = PXEServiceManager(tmp, runner=runner, preflight=lambda _config: None,
                                       firewall=firewall, boot_stager=lambda _config: None)
            with self.assertRaisesRegex(PXEServiceError, "firewall recovery"):
                second.stop()
            stopped = [argv[-1] for argv in calls if argv[:2] == ["/usr/bin/systemctl", "stop"]]
            self.assertEqual(len(stopped), 3)
            self.assertTrue((Path(tmp) / "active.json").exists())

    def test_rejects_symlink_runtime_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real"
            real.mkdir()
            link = Path(tmp) / "link"
            link.symlink_to(real)
            manager = PXEServiceManager(str(link), runner=lambda *a, **k: None, preflight=lambda _config: None, firewall=FakeFirewall(), boot_stager=lambda _config: None)
            with self.assertRaises(PXEServiceError):
                manager.start(config())


if __name__ == "__main__":
    unittest.main()
