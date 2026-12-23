import unittest

from feclora.network.pxe_config import (
    PXEConfigError,
    PXENetworkConfig,
    render_caddy,
    render_dnsmasq,
)


def proxy(**changes):
    values = dict(
        interface="enp1s0",
        address="192.0.2.1",
        prefix_length=24,
        mode="proxy",
        tftp_root="/srv/feclora/tftp",
        bios_boot_file="undionly.kpxe",
        uefi_boot_file="ipxe-snponly-x86_64.efi",
        http_root="/srv/feclora/http",
    )
    values.update(changes)
    return PXENetworkConfig(**values)


class PXEConfigTests(unittest.TestCase):
    def test_rejects_non_string_gateway_dns_and_pool_endpoints(self):
        invalid_profiles = (
            {"gateway": 3232235774},
            {"dns_server": 3232235774},
            {
                "mode": "isolated", "pool_start": 3221226004,
                "pool_end": "192.0.2.80", "authoritative_confirmed": True,
            },
            {
                "mode": "isolated", "pool_start": "192.0.2.20",
                "pool_end": 3221226064, "authoritative_confirmed": True,
            },
        )
        for changes in invalid_profiles:
            with self.subTest(changes=changes):
                with self.assertRaises(PXEConfigError):
                    render_dnsmasq(proxy(**changes))

    def test_rejects_non_string_dhcp_mode_without_type_error(self):
        for mode in ([], {}, 1):
            with self.subTest(mode=mode):
                with self.assertRaisesRegex(PXEConfigError, "DHCP mode"):
                    render_dnsmasq(proxy(mode=mode))

    def test_proxy_profile_has_no_lease_pool_and_binds_selected_address(self):
        rendered = render_dnsmasq(proxy())
        self.assertIn("user=dnsmasq", rendered)
        self.assertIn("interface=enp1s0", rendered)
        self.assertIn("listen-address=192.0.2.1", rendered)
        self.assertIn("dhcp-range=192.0.2.0,proxy", rendered)
        self.assertIn('dhcp-option-pxe=224,"http://192.0.2.1:8080/unattended-answer.json"', rendered)
        self.assertNotIn("dhcp-authoritative", rendered)
        self.assertNotIn("0.0.0.0", rendered)

    def test_proxy_rejects_address_pool_options(self):
        with self.assertRaisesRegex(PXEConfigError, "must not define"):
            render_dnsmasq(proxy(pool_start="192.0.2.20", pool_end="192.0.2.80"))

    def test_isolated_requires_explicit_confirmation_and_pool(self):
        with self.assertRaisesRegex(PXEConfigError, "confirmation"):
            render_dnsmasq(proxy(
                mode="isolated",
                pool_start="192.0.2.20",
                pool_end="192.0.2.80",
            ))

    def test_isolated_renders_authoritative_pool_only_after_confirmation(self):
        rendered = render_dnsmasq(proxy(
            mode="isolated",
            pool_start="192.0.2.20",
            pool_end="192.0.2.80",
            authoritative_confirmed=True,
        ))
        self.assertIn("dhcp-authoritative", rendered)
        self.assertIn("dhcp-range=192.0.2.20,192.0.2.80,255.255.255.0,1h", rendered)
        self.assertIn('dhcp-option=224,"http://192.0.2.1:8080/unattended-answer.json"', rendered)

    def test_isolated_does_not_advertise_server_as_an_implicit_gateway(self):
        rendered = render_dnsmasq(proxy(
            mode="isolated",
            pool_start="192.0.2.20",
            pool_end="192.0.2.80",
            authoritative_confirmed=True,
        ))
        self.assertNotIn("dhcp-option=option:router", rendered)

    def test_isolated_advertises_only_explicit_gateway(self):
        rendered = render_dnsmasq(proxy(
            mode="isolated",
            pool_start="192.0.2.20",
            pool_end="192.0.2.80",
            authoritative_confirmed=True,
            gateway="192.0.2.254",
        ))
        self.assertIn("dhcp-option=option:router,192.0.2.254", rendered)

    def test_rejects_tftp_root_with_config_whitespace(self):
        with self.assertRaisesRegex(PXEConfigError, "TFTP root"):
            render_dnsmasq(proxy(tftp_root="/srv/feclora boot"))

    def test_rejects_server_address_inside_pool(self):
        with self.assertRaisesRegex(PXEConfigError, "exclude the server"):
            render_dnsmasq(proxy(
                mode="isolated",
                pool_start="192.0.2.1",
                pool_end="192.0.2.80",
                authoritative_confirmed=True,
            ))

    def test_rejects_invalid_interface_and_wildcard_address(self):
        with self.assertRaises(PXEConfigError):
            render_dnsmasq(proxy(interface="bad interface"))
        with self.assertRaises(PXEConfigError):
            render_dnsmasq(proxy(address="0.0.0.0"))

    def test_admission_limits_are_optional_by_default(self):
        config = proxy()
        self.assertIsNone(config.max_clients)
        self.assertIsNone(config.max_duration_seconds)
        self.assertIn("dhcp-range=192.0.2.0,proxy", render_dnsmasq(config))

    def test_rejects_invalid_admission_limits(self):
        with self.assertRaisesRegex(PXEConfigError, "Maximum PXE clients"):
            render_dnsmasq(proxy(max_clients=0))
        with self.assertRaisesRegex(PXEConfigError, "Maximum PXE serving time"):
            render_dnsmasq(proxy(max_duration_seconds=30))

    def test_rejects_unsafe_lease_duration(self):
        with self.assertRaisesRegex(PXEConfigError, "Lease time"):
            render_dnsmasq(proxy(
                mode="isolated",
                pool_start="192.0.2.20",
                pool_end="192.0.2.80",
                authoritative_confirmed=True,
                lease_time="1h\\ndhcp-authoritative",
            ))

    def test_caddy_is_plain_http_and_bound_to_deployment_address(self):
        rendered = render_caddy(proxy())
        self.assertIn("http://192.0.2.1:8080", rendered)
        self.assertIn('root * "/srv/feclora/http"', rendered)
        self.assertIn("file_server", rendered)
        self.assertIn("handle /pxe/admit/*", rendered)
        self.assertIn("handle /pxe/boot/*", rendered)
        self.assertIn("handle /pxe/report/*", rendered)
        self.assertIn("handle /unattended-answer-boot.ipxe", rendered)
        self.assertIn("reverse_proxy 127.0.0.1:8765", rendered)
        self.assertNotIn("https://", rendered)
        self.assertNotIn("0.0.0.0", rendered)


if __name__ == "__main__":
    unittest.main()
