"""Static/native-shell readiness tests for the M04 smoke procedures."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CliPlatformInfrastructureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]

    def test_posix_smoke_script_is_executable_and_shell_syntax_is_valid(self) -> None:
        script = self.root / "scripts" / "smoke-posix.sh"
        self.assertTrue(script.is_file())
        if os.name != "nt":
            self.assertTrue(os.access(script, os.X_OK))
            result = subprocess.run(
                ["sh", "-n", str(script)], cwd=self.root, capture_output=True,
                text=True, encoding="utf-8", timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        contents = script.read_text(encoding="utf-8")
        for marker in ("PULSECLI_DB", "--no-index", "PULSECLI_WHEELHOUSE", "integrity_check",
                       "user_version", "--ascii", "--no-color", "College Ω"):
            self.assertIn(marker, contents)

    def test_windows_owner_script_covers_offline_install_unicode_paths_and_recovery(self) -> None:
        script = self.root / "scripts" / "smoke-windows.ps1"
        self.assertTrue(script.is_file())
        contents = script.read_text(encoding="utf-8-sig")
        helper = (script.parent / "smoke_support.py").read_text(encoding="utf-8")
        for marker in ("PULSECLI_DB", "College Ω", "Get-FileHash", "KeepWorkspace",
                       "smoke_support.py", "Wheelhouse"):
            self.assertIn(marker, contents)
        for marker in ("--no-index", "--find-links", "--db", "integrity_check",
                       "portable-backup", "--ascii", "--no-color", "ATTENDED", "PENDING"):
            self.assertIn(marker, helper)
        self.assertNotIn("pypi.org", contents.lower())
        self.assertNotIn("https://", contents.lower())

    def test_windows_owner_script_is_utf8_bom_safe_versioned_and_avoids_automatic_variables(self) -> None:
        script = self.root / "scripts" / "smoke-windows.ps1"
        raw = script.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "Windows PowerShell 5.1 requires a UTF-8 BOM for this Unicode script")
        contents = raw.decode("utf-8-sig")
        self.assertNotRegex(contents, r"(?i)\$home\b")
        for marker in ("1.4.0rc1", "PYTHONPATH", "Get-FileHash", "finally"):
            self.assertIn(marker, contents)
        helper = (script.parent / "smoke_support.py").read_text(encoding="utf-8")
        self.assertNotIn("getsitepackages()[0]", helper)
        self.assertIn("sys.prefix", helper)
        self.assertIn("sysconfig.get_path('purelib')", helper)
        self.assertIn("[Environment]::SetEnvironmentVariable", contents)
        self.assertNotIn("$originalPythonPath", contents)
        posix = (self.root / "scripts" / "smoke-posix.sh").read_text(encoding="utf-8")
        self.assertNotIn("from packaging.version import Version", posix)
        self.assertIn("0x2500 <= ord(char) <= 0x257F", posix)

    def test_timeout_terminates_child_and_releases_temporary_directory(self):
        from scripts.smoke_support import run
        with tempfile.TemporaryDirectory(prefix="Timeout Ω ") as folder:
            with self.assertRaises(subprocess.TimeoutExpired):
                run([sys.executable, "-c", "while True: pass"], folder, os.environ.copy(), timeout=0.2)
        self.assertFalse(Path(folder).exists())

    def test_split_dependency_roots_include_transitive_requirements(self):
        from scripts.smoke_support import check_roots

        # No transitive dependency may escape the new purelib.
        site = self.root / "temporary site Ω"
        check_roots(site, [site, site])
        with self.assertRaisesRegex(RuntimeError, "Unexpected dependency"):
            check_roots(site, [site, self.root / "host", site])

    def test_platform_procedure_explicitly_marks_native_windows_and_macos_status(self) -> None:
        guide = (self.root / "docs" / "TESTING.md").read_text(encoding="utf-8")
        for marker in ("Native Windows 11", "not been executed", "WSL", "Native macOS",
                       "owner procedure", "independent certification", "--no-index"):
            self.assertIn(marker, guide)


if __name__ == "__main__":
    unittest.main()
