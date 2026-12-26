from __future__ import annotations

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class KioskBootConfigurationTests(unittest.TestCase):
    def read(self, relative: str) -> str:
        return (ROOT / relative).read_text(encoding="utf-8")

    def test_gtk_is_the_only_operator_interface_on_tty1(self):
        service = self.read("feclora/data/feclora-gtk.service")
        kickstart = self.read("build/kickstarts/feclora-live.ks")
        self.assertIn("ExecStart=/usr/bin/weston --config=/run/feclora/weston.ini -B drm --renderer=pixman --shell=kiosk-shell.so --idle-time=0 -- /usr/bin/python3 -m feclora.gui_gtk", service)
        self.assertIn("After=systemd-tmpfiles-setup.service", service)
        self.assertIn("feclora-runtime.conf", kickstart)
        self.assertIn("weston-default.ini", kickstart)
        self.assertIn("feclora-gtk-restart.service", kickstart)
        restart = self.read("feclora/data/feclora-gtk-restart.service")
        self.assertIn("Type=oneshot", restart)
        self.assertIn("systemctl restart feclora-gtk.service", restart)
        runtime = self.read("feclora/data/feclora-runtime.conf")
        default = self.read("feclora/data/weston-default.ini")
        self.assertIn("d /run/feclora 0755 root root -", runtime)
        self.assertIn("C /run/feclora/weston.ini", runtime)
        self.assertIn("keymap_layout=us", default)

    def test_official_fedora_graphical_packages_are_in_the_live_image(self):
        kickstart = self.read("build/kickstarts/feclora-live.ks")
        for package in ("weston", "gtk4", "libadwaita", "python3-gobject", "python3-cairo"):
            self.assertIn(f"\n{package}\n", kickstart)
        self.assertIn("-xorg-x11-server-Xwayland", kickstart)
        self.assertIn("-xorg-x11-server-Xorg", kickstart)
        self.assertIn("-openbox", kickstart)

    def test_gtk_first_render_and_tty_ownership(self):
        service = self.read("feclora/data/feclora-gtk.service")
        ready = self.read("feclora/data/feclora-gtk-ready")
        self.assertIn("TTYPath=/dev/tty1", service)
        self.assertIn("kmsconvt@tty1.service", service)
        self.assertIn("ExecStartPost=+/usr/libexec/feclora/feclora-gtk-ready", service)
        self.assertIn("FECLORA_BOOT_SMOKE gtk-rendered", ready)

    def test_gtk_wayland_service_creates_a_logind_pam_session(self):
        service = self.read("feclora/data/feclora-gtk.service")
        pam = self.read("feclora/data/feclora-wayland.pam")
        kickstart = self.read("build/kickstarts/feclora-live.ks")
        self.assertIn("PAMName=feclora-wayland", service)
        self.assertIn("Environment=LIBSEAT_BACKEND=logind", service)
        self.assertIn("Environment=XDG_SESSION_TYPE=wayland", service)
        self.assertIn("Environment=XDG_SEAT=seat0", service)
        self.assertIn("Environment=XDG_VTNR=1", service)
        self.assertIn("TTYPath=/dev/tty1", service)
        self.assertIn("session    required     pam_systemd.so type=wayland", pam)
        self.assertIn('install -m 0644 "$TARGET_ROOT/usr/share/feclora/python/feclora/data/feclora-wayland.pam" "$TARGET_ROOT/etc/pam.d/feclora-wayland"', kickstart)

    def test_tty2_is_the_only_root_maintenance_console(self):
        kickstart = self.read("build/kickstarts/feclora-live.ks")
        self.assertIn('enable feclora-gtk.service getty@tty2.service', kickstart)
        self.assertIn('mask getty@tty1.service', kickstart)
        self.assertNotIn('mask getty@tty1.service getty@tty2.service', kickstart)
        self.assertIn('ExecStart=-/usr/sbin/agetty --autologin root --noclear %I $TERM', kickstart)
        for tty in range(3, 7):
            self.assertIn(f'getty@tty{tty}.service', kickstart)
        self.assertIn('mask getty@tty3.service getty@tty4.service getty@tty5.service getty@tty6.service', kickstart)
        self.assertIn('mask kmsconvt@tty1.service kmsconvt@tty2.service kmsconvt@tty3.service', kickstart)

    def test_root_password_is_locked_in_the_live_image(self):
        kickstart = self.read("build/kickstarts/feclora-live.ks")
        self.assertIn("rootpw --lock", kickstart)

    def test_boot_smoke_expects_gtk_render_marker(self):
        smoke = self.read("tests/vm/run-boot-smoke.py")
        ready = self.read("feclora/data/feclora-gtk-ready")
        self.assertIn("FECLORA_BOOT_SMOKE gtk-rendered", smoke)
        self.assertIn("FECLORA_BOOT_SMOKE gtk-rendered", ready)
        self.assertNotIn("FECLORA_BOOT_SMOKE rendered", smoke)


if __name__ == "__main__":
    unittest.main()
