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

    def test_applies_persistent_and_active_console_keymap_without_shell(self):
        def runner(command, **kwargs):
            return Mock(returncode=0, stdout="", stderr="")
        with patch("feclora.system_preferences.subprocess.run", side_effect=runner) as run:
            with tempfile.TemporaryDirectory() as directory:
                config = Path(directory) / "keyboard-layout.conf"
                applied = set_keyboard_layout({"layout": "ca"}, config_path=config)
                self.assertIn("FECLORA_KEYBOARD_LAYOUT=ca", config.read_text())
                self.assertEqual(config.read_text(), "FECLORA_KEYBOARD_LAYOUT=ca\n")
        self.assertTrue(applied["applied"])
        self.assertEqual(applied["keymap"], "es")
        self.assertEqual(run.call_args_list[0].args[0], ["/usr/bin/localectl", "set-keymap", "es"])
        self.assertEqual(run.call_args_list[1].args[0], ["/usr/bin/loadkeys", "es"])
        self.assertIs(run.call_args_list[0].kwargs["check"], False)
        self.assertEqual(run.call_count, 2)

    def test_reads_the_exact_saved_layout_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "keyboard-layout.conf"
            config.write_text("FECLORA_KEYBOARD_LAYOUT=ca\n")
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
            with patch("feclora.system_preferences.KEYBOARD_CONFIG", config), \
                 patch("feclora.system_preferences.VCONSOLE_CONFIG", config.parent / "missing-vconsole.conf"), \
                 patch("feclora.system_preferences.os.lstat", side_effect=trusted_lstat):
                self.assertEqual(get_keyboard_layout()["layout"], "ca")

    def test_reads_saved_brazilian_portuguese_keyboard_layout_id(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "keyboard-layout.conf"
            config.write_text("FECLORA_KEYBOARD_LAYOUT=pt_BR\n")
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

            with patch("feclora.system_preferences.KEYBOARD_CONFIG", config):
                with patch("feclora.system_preferences.VCONSOLE_CONFIG", config.parent / "missing-vconsole.conf"):
                    with patch("feclora.system_preferences.os.lstat", side_effect=trusted_lstat):
                        self.assertEqual(get_keyboard_layout()["layout"], "pt_BR")

    def test_reports_command_failure(self):
        result = Mock(returncode=1, stdout="", stderr="missing keymap")
        with patch("feclora.system_preferences.subprocess.run", return_value=result):
            with tempfile.TemporaryDirectory() as directory:
                with self.assertRaisesRegex(KeyboardLayoutError, "missing keymap"):
                    set_keyboard_layout({"layout": "us"}, config_path=Path(directory) / "keyboard-layout.conf")


if __name__ == "__main__":
    unittest.main()
