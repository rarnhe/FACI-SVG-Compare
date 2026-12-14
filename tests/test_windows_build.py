"""Validate batch file bytes on all hosts and failure diagnostics in Windows CMD."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build-exe.bat"


class WindowsBuildTests(unittest.TestCase):
    def test_ansi_compatible_windows_script(self):
        raw = SCRIPT.read_bytes()
        self.assertTrue(raw.isascii())
        self.assertTrue(raw.startswith(b"@echo off\r\n"))
        self.assertTrue(raw.endswith(b"\r\n"))
        self.assertEqual(raw, b"\r\n".join(raw.splitlines()) + b"\r\n")

    def test_fixed_embedded_python_and_windowed_build(self):
        script = SCRIPT.read_text(encoding="ascii")
        assignments = [line for line in script.splitlines() if 'set "FACI_PYTHON=' in line]
        self.assertEqual(assignments, [r'set "FACI_PYTHON=..\python-3.14.6-embed-amd64\python.exe"'])
        self.assertIn('"%FACI_PYTHON%" -u -m PyInstaller', script)
        self.assertIn("--windowed", script)
        self.assertNotIn("--console", script)

    @unittest.skipUnless(os.name == "nt", "requires Windows CMD")
    def test_missing_and_empty_html_are_reported_from_another_directory(self):
        with TemporaryDirectory() as tmp:
            project = Path(tmp) / "FACI test"
            (project / "scripts").mkdir(parents=True)
            (project / "dist").mkdir()
            (project / "__main__.py").touch()
            shutil.copy2(SCRIPT, project / "scripts")
            for empty in (False, True):
                if empty:
                    (project / "dist" / "index.html").touch()
                result = subprocess.run(
                    r'cmd.exe /d /c call "FACI test\scripts\build-exe.bat"',
                    cwd=tmp, capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 1)
                self.assertIn(b"[FACI] Starting", result.stdout)
                self.assertIn(b"build-standalone.mjs", result.stdout)
