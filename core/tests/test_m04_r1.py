"""Focused PULSE-M04-R1 regressions for daily attendance review."""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from typer.testing import CliRunner

from pulsecli.academics import add_semester
from pulsecli.attendance import add_subject, log_attendance
from pulsecli.cli import app
from pulsecli.database import get_connection
from pulsecli.portable_backup import create_portable_backup, restore_portable_backup
from pulsecli.timetable import add_additional_session, add_rule, generate_timetable


class TodayReviewCorrectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="pulsecli-m04-r1-today-")
        self.root = Path(self.temp.name)
        self.db = self.root / "academic records.db"
        self.runner = CliRunner()
        self.today = date.today()
        with get_connection(self.db) as connection:
            self.semester_id = add_semester(
                connection, "Selected Semester", self.today - timedelta(days=10),
                self.today + timedelta(days=20), make_current=True,
            )
            self.subject_id = add_subject(
                connection, "Mathematics", semester_name="Selected Semester",
            )
            self.occurrence_id = add_additional_session(
                connection, "Mathematics", scheduled_on=self.today,
                starts_at="09:00", ends_at="10:00", semester_id=self.semester_id,
            )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def invoke(self, database: Path | None = None, *args: str):
        return self.runner.invoke(app, ["--db", str(database or self.db), *args])

    @staticmethod
    def fingerprint(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_migrated_v4_duplicate_fixture_shows_both_linked_record_and_occurrence_ids(self) -> None:
        from tests.test_m03_final import PopulatedSchemaV4PortableTests

        legacy_fixture = PopulatedSchemaV4PortableTests(
            "test_create_inspect_preview_and_restore_populated_v4_with_duplicate_link_quarantine"
        )
        legacy_fixture.setUp()
        try:
            package = self.root / "historical-v4-duplicate.pulsebackup"
            create_portable_backup(legacy_fixture.source, package)
            restored = self.root / "migrated-v5.db"
            details, safety_copy, restore_details = restore_portable_backup(
                package, restored, confirm=True,
            )
            self.assertEqual(details, restored.resolve())
            self.assertIsNone(safety_copy)
            self.assertEqual(restore_details["source_schema_version"], 4)
            self.assertEqual(restore_details["resulting_schema_version"], 5)
        finally:
            legacy_fixture.tearDown()

        selected = (self.today - timedelta(days=2)).isoformat()
        before = self.fingerprint(restored)
        result = self.invoke(restored, "today", "--date", selected)
        self.assertEqual(result.exit_code, 0, result.output)
        output = " ".join(result.output.split())
        self.assertIn("AMBIGUOUS", output)
        self.assertIn("attendance #1", output)
        self.assertIn("attendance #2", output)
        self.assertIn("Linked attendance record IDs requiring review: #1, #2", output)
        self.assertIn("Scheduled occurrence IDs requiring review: #1, #2", output)
        self.assertIn("0 attended / 0 skipped (0 total)", output)
        self.assertIn("Past date:", output)
        self.assertEqual(self.fingerprint(restored), before)

    def test_cancelled_occurrence_with_inconsistent_link_is_visible_but_never_trusted(self) -> None:
        with get_connection(self.db) as connection:
            attendance_id = log_attendance(
                connection, "Mathematics", "attended", occurred_on=self.today,
                scheduled_session_id=self.occurrence_id,
            )
            # This deliberately emulates an inconsistent historical import;
            # the ordinary service layer correctly prevents this transition.
            connection.execute(
                "UPDATE scheduled_sessions SET status='cancelled', cancellation_reason='legacy cancellation' WHERE id=?",
                (self.occurrence_id,),
            )
        before = self.fingerprint(self.db)
        result = self.invoke(self.db, "today", "--date", self.today.isoformat())
        self.assertEqual(result.exit_code, 0, result.output)
        output = " ".join(result.output.split())
        self.assertIn("READ-ONLY DATA REVIEW", output)
        self.assertIn("CANCELLED", output)
        self.assertIn(f"attendance record #{attendance_id}", output.lower())
        self.assertIn(f"occurrence #{self.occurrence_id}", output.lower())
        self.assertIn(f"Linked attendance record IDs requiring review: #{attendance_id}", output)
        self.assertIn("UNVALIDATED", output)
        self.assertIn("DIAGNOSTIC ONLY", output)
        self.assertNotIn("Trusted attendance", output)
        self.assertNotIn("Timetable coverage:", output)
        self.assertNotIn("attended /", output)
        self.assertEqual(self.fingerprint(self.db), before)

    def test_unknown_semester_records_are_reported_without_assignment_and_other_semesters_excluded(self) -> None:
        with get_connection(self.db) as connection:
            unknown_cursor = connection.execute(
                """INSERT INTO attendance
                   (subject_id,semester_id,kind,status,occurred_on,note,session_number)
                   VALUES (?,?,?,?,?,?,?)""",
                (self.subject_id, None, "class", "attended", self.today.isoformat(),
                 "historical semester not resolved", 9),
            )
            unknown_id = int(unknown_cursor.lastrowid)
            other_semester = add_semester(
                connection, "Unrelated Semester", self.today - timedelta(days=2),
                self.today + timedelta(days=2), make_current=False,
            )
            add_subject(connection, "Unrelated Subject", semester_name="Unrelated Semester")
            unrelated_cursor = connection.execute(
                """INSERT INTO attendance
                   (subject_id,semester_id,kind,status,occurred_on,note,session_number)
                   VALUES ((SELECT id FROM subjects WHERE name='Unrelated Subject'),?,?,?,?,?,?)""",
                (other_semester, "class", "attended", self.today.isoformat(), "other semester", 1),
            )
            unrelated_id = int(unrelated_cursor.lastrowid)
        before = self.fingerprint(self.db)
        result = self.invoke(self.db, "today", "--date", self.today.isoformat())
        self.assertEqual(result.exit_code, 0, result.output)
        output = " ".join(result.output.split())
        self.assertIn("unknown semester membership", output.lower())
        self.assertIn(f"Attendance #{unknown_id}", output)
        self.assertIn("not assigned to this semester", output)
        self.assertNotIn(f"Attendance #{unrelated_id}", output)
        self.assertIn("0 attended / 0 skipped (0 total)", output)
        self.assertEqual(self.fingerprint(self.db), before)

    def test_past_current_future_and_incomplete_vs_complete_empty_coverage_are_distinct(self) -> None:
        for chosen, label in (
            (self.today - timedelta(days=1), "Past date:"),
            (self.today, "Current date:"),
            (self.today + timedelta(days=1), "Future date:"),
        ):
            with self.subTest(date=chosen):
                result = self.invoke(self.db, "today", "--date", chosen.isoformat())
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertIn(label, result.output)
                self.assertIn("Timetable coverage: INCOMPLETE / UNVERIFIED", result.output)

        complete_db = self.root / "complete empty day.db"
        with get_connection(complete_db) as connection:
            semester = add_semester(
                connection, "Covered Semester", self.today - timedelta(days=5),
                self.today + timedelta(days=8), make_current=True,
            )
            add_subject(connection, "Covered Subject", semester_name="Covered Semester")
            non_today_weekday = self.today.isoweekday() % 7 + 1
            add_rule(
                connection, "Covered Subject", weekday=non_today_weekday,
                starts_at="09:00", ends_at="10:00", semester_id=semester,
            )
            generate_timetable(connection, semester)
        empty_day = self.invoke(complete_db, "today", "--date", self.today.isoformat())
        self.assertEqual(empty_day.exit_code, 0, empty_day.output)
        self.assertIn("Timetable coverage: COMPLETE", empty_day.output)
        self.assertIn("No scheduled occurrences for this date; timetable coverage is verified", empty_day.output)

        ungenerated_db = self.root / "un generated empty day.db"
        with get_connection(ungenerated_db) as connection:
            add_semester(
                connection, "Ungenerated Semester", self.today - timedelta(days=5),
                self.today + timedelta(days=8), make_current=True,
            )
        ungenerated = self.invoke(ungenerated_db, "today", "--date", self.today.isoformat())
        self.assertEqual(ungenerated.exit_code, 0, ungenerated.output)
        self.assertIn("Timetable coverage: INCOMPLETE / UNVERIFIED", ungenerated.output)
        self.assertIn("No scheduled occurrences are materialized", ungenerated.output)
        self.assertIn("ungenerated or incomplete", ungenerated.output)

    def test_independent_unlinked_attendance_remains_visible_and_uses_existing_trust_semantics(self) -> None:
        with get_connection(self.db) as connection:
            record_id = log_attendance(
                connection, "Mathematics", "attended", occurred_on=self.today,
                session_number=7,
            )
        before = self.fingerprint(self.db)
        result = self.invoke(self.db, "today", "--date", self.today.isoformat())
        self.assertEqual(result.exit_code, 0, result.output)
        output = " ".join(result.output.split())
        self.assertIn("Unlinked attendance records", output)
        self.assertIn("origin not independently verified", output)
        self.assertIn(f"Attendance #{record_id}", output)
        self.assertIn("1 attended / 0 skipped (1 total)", output)
        self.assertNotIn("manual entry", output.lower())
        self.assertEqual(self.fingerprint(self.db), before)

    def test_failed_read_only_execution_does_not_repair_or_mutate_database(self) -> None:
        invalid = self.root / "unsupported-schema.db"
        with closing(sqlite3.connect(invalid)) as connection, connection:
            connection.execute("PRAGMA user_version=4")
        before = self.fingerprint(invalid)
        result = self.invoke(invalid, "today", "--date", self.today.isoformat())
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn("canonical released PulseCLI", result.output + result.stderr)
        self.assertEqual(self.fingerprint(invalid), before)

        invalid_date_before = self.fingerprint(self.db)
        invalid_date = self.invoke(self.db, "today", "--date", "2026-02-30")
        self.assertEqual(invalid_date.exit_code, 1, invalid_date.output)
        self.assertEqual(self.fingerprint(self.db), invalid_date_before)


if __name__ == "__main__":
    unittest.main()
