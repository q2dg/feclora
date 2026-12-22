from __future__ import annotations

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class KioskBootConfigurationTests(unittest.TestCase):
    def read(self, relative: str) -> str:
        return (ROOT / relative).read_text(encoding="utf-8")

    def test_gtk_is_the_only_operator_interface_on_tty1(self):
        service = self.read("src/feclora/data/feclora-gtk.service")
        kickstart = self.read("kickstart/feclora-live.ks")
        self.assertIn("ExecStart=/usr/bin/weston --no-config -B drm --renderer=pixman --shell=kiosk-shell.so --idle-time=0 -- /usr/bin/python3 -m feclora.gui_gtk", service)
        self.assertIn("enable feclora-gtk.service feclora-root-terminal.service", kickstart)
        self.assertNotIn("feclora-tui", kickstart)
        self.assertNotIn("python3-textual", kickstart)

    def test_stock_graphical_packages_are_not_in_the_live_image_manifest(self):
        kickstart = self.read("kickstart/feclora-live.ks")
        base = self.read("packages/base.txt")
        runtime = self.read("packages/wayland-candidate-runtime.txt")
        for package in ("weston", "weston-libs", "gtk4", "libadwaita"):
            self.assertNotIn(f"\\n{package}\\n", kickstart)
            self.assertNotIn(f"\\n{package}\\n", base)
            self.assertIn(f"\\n{package}\\n", runtime)
        self.assertIn("\\npython3-gobject\\n", runtime)
        self.assertIn("\\npython3-cairo\\n", runtime)
        self.assertIn("-xorg-x11-server-Xwayland", kickstart)
        self.assertIn("-xorg-x11-server-Xorg", kickstart)
        self.assertIn("-openbox", kickstart)

    def test_gtk_first_render_and_tty_ownership(self):
        service = self.read("src/feclora/data/feclora-gtk.service")
        ready = self.read("src/feclora/data/feclora-gtk-ready")
        self.assertIn("TTYPath=/dev/tty1", service)
        self.assertIn("Conflicts=getty@tty1.service", service)
        self.assertIn("kmsconvt@tty1.service", service)
        self.assertIn("ExecStartPost=+/usr/libexec/feclora/feclora-gtk-ready", service)
        self.assertIn("FECLORA_BOOT_SMOKE gtk-rendered", ready)

    def test_gtk_wayland_service_creates_a_logind_pam_session(self):
        service = self.read("src/feclora/data/feclora-gtk.service")
        pam = self.read("src/feclora/data/feclora-wayland.pam")
        kickstart = self.read("kickstart/feclora-live.ks")
        self.assertIn("PAMName=feclora-wayland", service)
        self.assertIn("Environment=LIBSEAT_BACKEND=logind", service)
        self.assertIn("Environment=XDG_SESSION_TYPE=wayland", service)
        self.assertIn("Environment=XDG_SEAT=seat0", service)
        self.assertIn("Environment=XDG_VTNR=1", service)
        self.assertIn("TTYPath=/dev/tty1", service)
        self.assertIn("session    required     pam_systemd.so type=wayland", pam)
        self.assertIn('install -m 0644 "$TARGET_ROOT/usr/share/feclora/python/feclora/data/feclora-wayland.pam" "$TARGET_ROOT/etc/pam.d/feclora-wayland"', kickstart)

    def test_tty2_remains_independent_root_maintenance(self):
        terminal = self.read("src/feclora/data/feclora-root-terminal.service")
        kickstart = self.read("kickstart/feclora-live.ks")
        self.assertIn("TTYPath=/dev/tty2", terminal)
        self.assertIn("Conflicts=getty@tty2.service kmsconvt@tty2.service", terminal)
        self.assertIn("enable feclora-gtk.service feclora-root-terminal.service", kickstart)
        self.assertIn("mask getty@tty1.service getty@tty2.service", kickstart)
        self.assertIn("mask kmsconvt@tty1.service kmsconvt@tty2.service kmsconvt@tty3.service kmsconvt@tty4.service kmsconvt@tty5.service kmsconvt@tty6.service", kickstart)

    def test_boot_smoke_expects_gtk_render_marker(self):
        smoke = self.read("tests/vm/run-boot-smoke.py")
        ready = self.read("src/feclora/data/feclora-gtk-ready")
        self.assertIn("FECLORA_BOOT_SMOKE gtk-rendered", smoke)
        self.assertIn("FECLORA_BOOT_SMOKE gtk-rendered", ready)
        self.assertNotIn("FECLORA_BOOT_SMOKE rendered", smoke)


if __name__ == "__main__":
    unittest.main()
