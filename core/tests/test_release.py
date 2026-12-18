"""RC1 metadata and P-050 regression checks."""
from pathlib import Path
import sys
import unittest

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version

import pulsecli

ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf8"))["project"]


class ReleaseMetadataTests(unittest.TestCase):
    def test_click_is_direct_and_unconditional(self):
        click, = [r for r in map(Requirement, PROJECT["dependencies"]) if r.name.lower() == "click"]
        self.assertIsNone(click.marker)
        self.assertIsNone(click.url)
        self.assertIn("8.3.3", click.specifier)
        self.assertNotIn("9.0", click.specifier)

    def test_requirement_ranges_and_install_list_agree(self):
        requirements = (ROOT / "requirements.txt").read_text().splitlines()
        self.assertEqual(set(map(Requirement, PROJECT["dependencies"])), set(map(Requirement, requirements)))
        self.assertEqual({r.name for r in map(Requirement, requirements)}, {"typer", "rich", "click"})
        self.assertTrue(all(not s.operator.startswith("==") for r in map(Requirement, requirements)
                            for s in r.specifier))

    def test_rc_version_license_and_supported_interpreters(self):
        self.assertEqual(PROJECT["version"], pulsecli.__version__)
        self.assertEqual(Version(PROJECT["version"]).pre, ("rc", 1))
        self.assertEqual(PROJECT["license"], "MIT")
        self.assertIn("LICENSE", PROJECT["license-files"])
        supported = SpecifierSet(PROJECT["requires-python"])
        self.assertNotIn("3.9", supported)
        for minor in range(10, 15):
            self.assertIn(f"3.{minor}", supported)

    def test_console_entry_points_to_actual_application(self):
        from pulsecli.cli import app
        self.assertEqual(PROJECT["scripts"], {"pulse": "pulsecli.cli:app"})
        self.assertTrue(callable(app))
