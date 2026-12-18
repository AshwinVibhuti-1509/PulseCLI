"""PULSE-M04 CLI discoverability and command-compatibility checks."""
from __future__ import annotations

import unittest

from click import unstyle
from typer.testing import CliRunner

from pulsecli import __version__
from pulsecli.cli import app


class CliHelpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = CliRunner()

    def test_root_help_groups_commands_and_exposes_global_controls(self) -> None:
        result = self.runner.invoke(app, ["--help"])
        self.assertEqual(result.exit_code, 0, result.stdout)
        # Rich can style the two dashes of a flag separately on GitHub Actions.
        help_text = unstyle(result.stdout)
        for panel in (
            "Academic setup",
            "Daily activity",
            "Study tracking",
            "Attendance planning and timetable",
            "Analytics and export",
            "Recovery and maintenance",
        ):
            self.assertIn(panel, help_text)
        for item in ("today", "subject", "semester", "attendance", "timetable", "forecast",
                     "analytics", "export", "backup", "restore", "portable-backup", "--db",
                     "--no-color", "--ascii", "PULSECLI_DB"):
            self.assertIn(item, help_text)

    def test_child_help_documents_today_forecast_and_legacy_backup(self) -> None:
        today = self.runner.invoke(app, ["today", "--help"])
        forecast = self.runner.invoke(app, ["forecast", "--help"])
        scenario = self.runner.invoke(app, ["forecast", "scenario", "--help"])
        backup = self.runner.invoke(app, ["backup", "--help"])
        for result in (today, forecast, scenario, backup):
            self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("--semester", unstyle(today.stdout))
        self.assertIn("--date", unstyle(today.stdout))
        self.assertIn("read-only", unstyle(today.stdout))
        self.assertIn("scenario", unstyle(forecast.stdout))
        self.assertIn("--attend", unstyle(scenario.stdout))
        self.assertIn("--skip", unstyle(scenario.stdout))
        self.assertIn("DESTINATION", unstyle(backup.stdout))

    def test_target_version_is_the_authorized_dev0_candidate(self) -> None:
        self.assertEqual(__version__, "1.4.0rc1")


if __name__ == "__main__":
    unittest.main()
