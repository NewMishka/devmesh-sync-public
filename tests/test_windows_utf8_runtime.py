"""Regression tests: CLI must render Cyrillic even with a legacy Windows locale."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "codex_sync.py"


class WindowsConsoleEncoding(unittest.TestCase):
    def test_help_works_with_legacy_cp1252_console(self):
        env = os.environ.copy()
        env["PYTHONUTF8"] = "0"
        env["PYTHONIOENCODING"] = "cp1252"
        result = subprocess.run([sys.executable, str(SCRIPT), "--help"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=env, timeout=20)
        self.assertEqual(result.returncode, 0,
                         result.stderr.decode('utf-8', errors='replace'))
        self.assertIn("Проверка конфигурации", result.stdout.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
