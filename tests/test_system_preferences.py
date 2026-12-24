import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from feclora.system_preferences import (
    KEYMAPS, SUPPORTED_LANGUAGES, XKB_LAYOUTS, KeyboardLayoutError, configure_wayland_keyboard,
    get_keyboard_layout, set_keyboard_layout,
)


class KeyboardLayoutTests(unittest.TestCase):
    def test_xkb_and_interface_allowlists_match_the_visible_selectors(self):
        from feclora.ui_catalog import KEYBOARD_LAYOUTS, UI_LANGUAGES
        self.assertEqual(set(XKB_LAYOUTS), set(KEYMAPS))
        self.assertLessEqual({value for _label, value in KEYBOARD_LAYOUTS}, set(XKB_LAYOUTS))
        self.assertEqual(SUPPORTED_LANGUAGES, {value for _label, value in UI_LANGUAGES})

    def test_layout_aliases_are_allowlisted_and_resolve_to_kernel_keymaps(self):
        self.assertEqual(KEYMAPS["ca"], "es")
        self.assertEqual(KEYMAPS["eu"], "es")
        self.assertEqual(KEYMAPS["ja"], "jp106")

    def test_rejects_unknown_layout_before_running_commands(self):
        with patch("feclora.system_preferences.subprocess.run") as run:
            with self.assertRaises(KeyboardLayoutError):
                set_keyboard_layout({"layout": "../../etc/passwd"})
        run.assert_not_called()

    def test_requires_exact_parameter_shape(self):
        with patch("feclora.system_preferences.subprocess.run") as run:
            with self.assertRaises(KeyboardLayoutError):
                set_keyboard_layout({"layout": "us", "command": "arbitrary"})
        run.assert_not_called()

    def test_applies_only_to_the_current_live_session(self):
        result = Mock(returncode=0, stdout="", stderr="")
        with patch("feclora.system_preferences.subprocess.run", return_value=result) as run:
            applied = set_keyboard_layout({"layout": "ca"})
        self.assertTrue(applied["applied"])
        self.assertFalse(applied["persistent"])
        self.assertEqual(applied["scope"], "Linux virtual consoles (TTY) only")
        self.assertFalse(applied["wayland_applied"])
        self.assertIn("Weston/Wayland", applied["wayland_note"])
        self.assertEqual(applied["keymap"], "es")
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["/usr/bin/loadkeys", "es"])
        self.assertIs(run.call_args.kwargs["check"], False)

    def test_does_not_call_localectl_or_write_keyboard_preference(self):
        result = Mock(returncode=0, stdout="", stderr="")
        with patch("feclora.system_preferences.subprocess.run", return_value=result) as run, \
             patch("feclora.system_preferences.Path.write_text") as write_text:
            set_keyboard_layout({"layout": "pt_BR"})
        self.assertEqual(run.call_args.args[0], ["/usr/bin/loadkeys", "br-abnt2"])
        write_text.assert_not_called()

    def test_reads_the_boot_default_from_virtual_console_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "vconsole.conf"
            config.write_text('KEYMAP="es"\n', encoding="utf-8")
            original_lstat = os.lstat

            def trusted_lstat(path):
                info = original_lstat(path)
                if Path(path) == config:
                    return type("TrustedStat", (), {
                        "st_mode": stat.S_IFREG | 0o644,
                        "st_uid": 0,
                        "st_size": info.st_size,
                    })()
                return info

            with patch("feclora.system_preferences.VCONSOLE_CONFIG", config), \
                 patch("feclora.system_preferences.os.lstat", side_effect=trusted_lstat):
                self.assertEqual(get_keyboard_layout()["layout"], "es")

    def test_weston_configuration_is_written_to_ephemeral_runtime_and_restarts_kiosk(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "feclora"
            runtime.mkdir()
            weston = runtime / "weston.ini"
            session = runtime / "session.json"
            results = [Mock(returncode=0, stdout="", stderr=""), Mock(returncode=0, stdout="", stderr="")]
            original_lstat = os.lstat

            def trusted_lstat(path):
                if Path(path) == runtime:
                    return type("TrustedDir", (), {"st_mode": stat.S_IFDIR | 0o755, "st_uid": 0})()
                return original_lstat(path)

            with patch("feclora.system_preferences.RUNTIME_DIRECTORY", runtime), patch("feclora.system_preferences.WESTON_CONFIG", weston), patch("feclora.system_preferences.SESSION_STATE", session), patch("feclora.system_preferences.os.lstat", side_effect=trusted_lstat), patch("feclora.system_preferences.os.fchown"), patch("feclora.system_preferences.subprocess.run", side_effect=results) as run:
                applied = configure_wayland_keyboard({"layout": "pt_BR", "language": "pt_BR"})

            self.assertTrue(applied["wayland_configured"])
            self.assertFalse(applied["wayland_applied"])
            self.assertTrue(applied["restart_requested"])
            self.assertFalse(applied["persistent"])
            self.assertEqual(applied["xkb_layout"], "br")
            self.assertEqual(applied["xkb_variant"], "abnt2")
            self.assertIn("keymap_layout=br", weston.read_text(encoding="utf-8"))
            self.assertIn("keymap_variant=abnt2", weston.read_text(encoding="utf-8"))
            self.assertEqual(__import__("json").loads(session.read_text(encoding="utf-8")), {"schema_version": 1, "layout": "pt_BR", "language": "pt_BR"})
            self.assertEqual(run.call_args_list[0].args[0], ["/usr/bin/loadkeys", "br-abnt2"])
            self.assertEqual(run.call_args_list[1].args[0], ["/usr/bin/systemctl", "start", "--no-block", "feclora-gtk-restart.service"])

    def test_weston_configuration_rejects_untrusted_layout_and_language(self):
        with patch("feclora.system_preferences.subprocess.run") as run:
            with self.assertRaises(KeyboardLayoutError):
                configure_wayland_keyboard({"layout": "ar;touch /tmp/pwned", "language": "en"})
            with self.assertRaises(KeyboardLayoutError):
                configure_wayland_keyboard({"layout": "us", "language": "../../etc/passwd"})
        run.assert_not_called()

    def test_keyboard_query_prefers_ephemeral_weston_session_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory) / "session.json"
            session.write_text('{"schema_version":1,"layout":"ca","language":"ca"}', encoding="utf-8")
            original_lstat = os.lstat

            def trusted_lstat(path):
                info = original_lstat(path)
                if Path(path) == session:
                    return type("TrustedFile", (), {"st_mode": stat.S_IFREG | 0o644, "st_uid": 0, "st_size": info.st_size})()
                return info

            with patch("feclora.system_preferences.SESSION_STATE", session), patch("feclora.system_preferences.os.lstat", side_effect=trusted_lstat):
                self.assertEqual(get_keyboard_layout()["layout"], "ca")

    def test_reports_command_failure(self):
        result = Mock(returncode=1, stdout="", stderr="missing keymap")
        with patch("feclora.system_preferences.subprocess.run", return_value=result):
            with self.assertRaisesRegex(KeyboardLayoutError, "missing keymap"):
                set_keyboard_layout({"layout": "us"})


if __name__ == "__main__":
    unittest.main()
