import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from feclora.system_preferences import (
    KEYMAPS, KeyboardLayoutError, get_keyboard_layout, set_keyboard_layout,
)


class KeyboardLayoutTests(unittest.TestCase):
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

    def test_reports_command_failure(self):
        result = Mock(returncode=1, stdout="", stderr="missing keymap")
        with patch("feclora.system_preferences.subprocess.run", return_value=result):
            with self.assertRaisesRegex(KeyboardLayoutError, "missing keymap"):
                set_keyboard_layout({"layout": "us"})


if __name__ == "__main__":
    unittest.main()
