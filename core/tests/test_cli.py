"""End-to-end CLI tests isolated to temporary SQLite databases."""

import tempfile
import unittest
from pathlib import Path

from typer.testing import CliRunner

from pulsecli.cli import app
from pulsecli.database import get_connection


class CliIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "cli-test.db"
        self.runner = CliRunner()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def invoke(self, *args: str):
        return self.runner.invoke(app, ["--db", str(self.db_path), *args])

    def test_subject_semester_and_attendance_record_workflow(self) -> None:
        result = self.invoke("init")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("Schema version: 5", result.stdout)

        result = self.invoke(
            "semester", "add", "Semester 3", "--start-date", "2026-08-01",
            "--end-date", "2026-12-31", "--current",
        )
        self.assertEqual(result.exit_code, 0, result.stdout)

        result = self.invoke("subject", "add", "Engineering Mathematics", "--code", "24MAT101", "--semester", "Semester 3")
        self.assertEqual(result.exit_code, 0, result.stdout)

        result = self.invoke("attendance", "log", "Engineering Mathematics", "skipped", "--kind", "lab", "--date", "2026-11-24", "--note", "Wrong entry")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("record ID 1", result.stdout)

        result = self.invoke("attendance", "history")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("24MAT101", result.stdout)
        self.assertIn("Wrong", result.stdout)
        with get_connection(self.db_path) as connection:
            joined = connection.execute(
                "SELECT sem.name FROM attendance a JOIN subjects s ON s.id=a.subject_id "
                "JOIN semesters sem ON sem.id=a.semester_id WHERE a.id=1"
            ).fetchone()
        self.assertEqual(joined["name"], "Semester 3")

        result = self.invoke("attendance", "edit", "1", "--status", "attended", "--note", "Corrected lab")
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke("attendance", "history")
        self.assertIn("ATTENDED", result.stdout)
        self.assertIn("Corrected", result.stdout)
        self.assertIn("Record #1", result.stdout)

        result = self.invoke("attendance", "delete", "1", "--yes")
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke("attendance", "history")
        self.assertIn("No entries yet", result.stdout)

    def test_configurable_targets_are_used_by_attendance_report(self) -> None:
        self.invoke("subject", "add", "Physics")
        self.invoke("attendance", "log", "Physics", "attended")
        result = self.invoke("config", "attendance", "--primary", "90", "--secondary", "80")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("Primary minimum:   90%", result.stdout)

        result = self.invoke("attendance", "report")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("90% rule", result.stdout)
        self.assertIn("80% rule", result.stdout)

    def test_invalid_cli_input_returns_clean_error(self) -> None:
        result = self.invoke("attendance", "log", "Unknown", "absent")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Error:", result.stdout)
        self.assertNotIn("Traceback", result.stdout)

        result = self.invoke("attendance", "log", "Unknown", "attended", "--date", "2026-99-99")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Error:", result.stdout)
        self.assertNotIn("Traceback", result.stdout)

    def test_database_failure_is_reported_without_traceback(self) -> None:
        directory_as_db = self.root / "not-a-database"
        directory_as_db.mkdir()
        result = self.runner.invoke(app, ["--db", str(directory_as_db), "init"])
        self.assertEqual(result.exit_code, 2)
        self.assertIn("Error:", result.stdout)
        self.assertNotIn("Traceback", result.stdout)

    def test_backup_and_restore_cli_preserve_a_rollback_copy(self) -> None:
        self.invoke("subject", "add", "Original")
        backup_path = self.root / "manual-backup.db"
        result = self.invoke("backup", str(backup_path))
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertTrue(backup_path.exists())

        self.invoke("subject", "add", "Added Later")
        result = self.invoke("restore", str(backup_path), "--yes")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("Previous database preserved at:", result.stdout)

        with get_connection(self.db_path) as connection:
            names = [row["name"] for row in connection.execute("SELECT name FROM subjects ORDER BY name")]
        self.assertEqual(names, ["Original"])
        safety_files = list(self.root.glob("*.pre-restore-*.db"))
        self.assertEqual(len(safety_files), 1)

    def test_dashboard_uses_the_saved_primary_threshold(self) -> None:
        self.invoke("subject", "add", "Statistics")
        self.invoke("attendance", "log", "Statistics", "attended")
        self.invoke("attendance", "log", "Statistics", "skipped", "--session", "2")
        self.invoke("config", "attendance", "--primary", "60", "--secondary", "40")
        result = self.invoke("stats", "--days", "7")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("60% target", result.stdout)
        self.assertIn("WATCH", result.stdout)

    def test_zero_attendance_report_is_explicitly_no_data(self) -> None:
        result = self.invoke("subject", "add", "Chemistry")
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke("attendance", "report", "Chemistry")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("No data", result.stdout)
        self.assertIn("0/0", result.stdout)

    def test_db_status_reports_applied_migrations(self) -> None:
        result = self.invoke("db", "status")
        self.assertEqual(result.exit_code, 2, result.stdout)
        self.assertFalse(self.db_path.exists(), "status must not initialize or migrate an absent database")
        self.invoke("init")
        result = self.invoke("db", "status")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("academic_record_integrity", result.stdout)
        self.assertIn("record_identity_and_validation", result.stdout)
        self.assertIn("Schema: 5 / 5", result.stdout)

    def test_delete_requires_confirmation_when_yes_is_not_supplied(self) -> None:
        self.invoke("subject", "add", "Calculus")
        self.invoke("attendance", "log", "Calculus", "attended")
        result = self.runner.invoke(
            app,
            ["--db", str(self.db_path), "attendance", "delete", "1"],
            input="n\n",
        )
        self.assertNotEqual(result.exit_code, 0)
        with get_connection(self.db_path) as connection:
            count = connection.execute("SELECT COUNT(*) FROM attendance").fetchone()[0]
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
