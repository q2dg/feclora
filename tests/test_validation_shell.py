from __future__ import annotations

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ShellValidationTests(unittest.TestCase):
    def test_validate_checks_each_build_script_individually(self):
        source = (ROOT / "build/validate.sh").read_text(encoding="utf-8")
        self.assertIn(
            'for script in build/*.sh; do\n  bash -n "$script"\ndone',
            source,
        )
        self.assertNotIn("bash -n build/*.sh", source)


if __name__ == "__main__":
    unittest.main()
