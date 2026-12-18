"""PULSE-M02-R1 corrective regression tests for P-030 through P-034."""
from __future__ import annotations

import sqlite3
import tempfile
from contextlib import closing
import unittest
from io import StringIO
from unittest.mock import patch
from datetime import date, timedelta
from pathlib import Path

from typer.testing import CliRunner
from rich.console import Console

from pulsecli.academics import add_semester, update_subject
from pulsecli.attendance import (
    add_subject, attendance_data_quality, edit_attendance, log_attendance,
    reconcile_attendance_semester, summarize_attendance,
)
from pulsecli.cli import app
from pulsecli.dashboard import build_weekly_stats, render_dashboard
from pulsecli.database import (
    MIGRATION_NAMES, PulseDatabaseError, _connect, _migration_1, _migration_2,
    _migration_3, _migration_4, backup_database, get_connection,
    restore_database,
)
from pulsecli.forecast import build_forecast
from pulsecli.timetable import (
    add_additional_session, add_holiday, add_rule, cancel_session,
    generate_timetable, get_generation_status, reschedule_session,
)


class M02R1Case(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "r1.db"
        self.today = date.today()
        self.start = self.today + timedelta(days=1)
        self.end = self.start + timedelta(days=13)
        self.weekday = self.start.isoweekday()
        with get_connection(self.db) as con:
            self.semester_id = add_semester(con, "R1 Semester", self.start, self.end)
            self.subject_id = add_subject(con, "Mathematics", semester_name="R1 Semester")

    def tearDown(self):
        self.temp.cleanup()

    def open(self):
        return get_connection(self.db)

    def make_v4_with_duplicate_occurrences(self, path: Path) -> tuple[int, int, list[int]]:
        con = _connect(path)
        try:
            con.execute("BEGIN")
            con.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            for version, migration in enumerate((_migration_1, _migration_2, _migration_3, _migration_4), 1):
                migration(con)
                con.execute("INSERT INTO schema_migrations(version,name) VALUES (?,?)", (version, MIGRATION_NAMES[version]))
                con.execute(f"PRAGMA user_version={version}")
            sid = add_semester(con, "Legacy v4", self.start, self.end)
            subject_id = add_subject(con, "Legacy Maths", semester_name="Legacy v4")
            ids = []
            for _ in range(2):
                cursor = con.execute(
                    """INSERT INTO scheduled_sessions
                       (semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,origin,status)
                       VALUES (?,?,'class',?,'09:00','10:00','additional','scheduled')""",
                    (sid, subject_id, self.start.isoformat()),
                )
                ids.append(int(cursor.lastrowid))
            con.commit()
            return sid, subject_id, ids
        finally:
            con.close()


class DuplicatePhysicalOccurrenceTests(M02R1Case):
    def test_recurring_and_additional_duplicate_is_rejected(self):
        with self.open() as con:
            add_rule(con, "Mathematics", weekday=self.weekday, starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            with self.assertRaisesRegex(ValueError, "identical active physical session"):
                add_additional_session(con, "Mathematics", scheduled_on=self.start,
                                       starts_at="09:00", ends_at="10:00")

    def test_recurring_and_rescheduled_duplicate_is_rejected(self):
        with self.open() as con:
            add_rule(con, "Mathematics", weekday=self.weekday, starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            rows = con.execute("SELECT id,scheduled_on FROM scheduled_sessions WHERE status='scheduled' ORDER BY scheduled_on").fetchall()
            self.assertGreaterEqual(len(rows), 2)
            with self.assertRaisesRegex(ValueError, "identical active physical session"):
                reschedule_session(con, int(rows[1]["id"]), scheduled_on=rows[0]["scheduled_on"],
                                   starts_at="09:00", ends_at="10:00")
            self.assertEqual(con.execute("SELECT status FROM scheduled_sessions WHERE id=?", (rows[1]["id"],)).fetchone()[0], "scheduled")

    def test_additional_and_rescheduled_duplicate_is_rejected(self):
        with self.open() as con:
            add_rule(con, "Mathematics", weekday=self.weekday, starts_at="08:00", ends_at="09:00")
            generate_timetable(con, self.semester_id)
            original = con.execute("SELECT id,scheduled_on FROM scheduled_sessions ORDER BY scheduled_on LIMIT 1").fetchone()
            target_day = self.start + timedelta(days=1)
            extra = add_additional_session(con, "Mathematics", scheduled_on=target_day,
                                           starts_at="10:00", ends_at="11:00")
            self.assertGreater(extra, 0)
            with self.assertRaisesRegex(ValueError, "identical active physical session"):
                reschedule_session(con, int(original["id"]), scheduled_on=target_day,
                                   starts_at="10:00", ends_at="11:00")
            self.assertEqual(con.execute("SELECT status FROM scheduled_sessions WHERE id=?", (original["id"],)).fetchone()[0], "scheduled")

    def test_generation_after_identical_additional_occurrence_rolls_back(self):
        with self.open() as con:
            add_rule(con, "Mathematics", weekday=self.weekday, starts_at="09:00", ends_at="10:00")
            add_additional_session(con, "Mathematics", scheduled_on=self.start,
                                   starts_at="09:00", ends_at="10:00")
            with self.assertRaisesRegex(ValueError, "generation conflict"):
                generate_timetable(con, self.semester_id)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM scheduled_sessions").fetchone()[0], 1)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM timetable_generation").fetchone()[0], 0)

    def test_distinct_daily_sessions_remain_allowed(self):
        with self.open() as con:
            first, _ = add_rule(con, "Mathematics", weekday=self.weekday, starts_at="09:00", ends_at="10:00")
            second, _ = add_rule(con, "Mathematics", weekday=self.weekday, starts_at="10:00", ends_at="11:00", kind="lab")
            self.assertNotEqual(first, second)
            generate_timetable(con, self.semester_id)
            rows = con.execute("SELECT COUNT(*) FROM scheduled_sessions WHERE scheduled_on=?", (self.start.isoformat(),)).fetchone()[0]
            self.assertEqual(rows, 2)

    def test_cancelled_identity_is_preserved_and_can_be_reused(self):
        with self.open() as con:
            add_rule(con, "Mathematics", weekday=self.weekday, starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            old = con.execute("SELECT id FROM scheduled_sessions ORDER BY id LIMIT 1").fetchone()
            cancel_session(con, int(old["id"]), "Teacher unavailable")
            new_id = add_additional_session(con, "Mathematics", scheduled_on=self.start,
                                            starts_at="09:00", ends_at="10:00")
            self.assertGreater(new_id, int(old["id"]))
            self.assertEqual(con.execute("SELECT status FROM scheduled_sessions WHERE id=?", (old["id"],)).fetchone()[0], "cancelled")

    def test_v4_migration_quarantines_duplicate_rows_without_deleting_ids(self):
        legacy = self.root / "ambiguous-v4.db"
        sid, subject_id, ids = self.make_v4_with_duplicate_occurrences(legacy)
        with get_connection(legacy) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 5)
            rows = con.execute("SELECT id,identity_conflict FROM scheduled_sessions ORDER BY id").fetchall()
            self.assertEqual([(int(row["id"]), int(row["identity_conflict"])) for row in rows], [(ids[0], 1), (ids[1], 1)])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM scheduled_sessions").fetchone()[0], 2)

    def test_v5_migration_failure_is_atomic_and_keeps_verified_v4_backup(self):
        legacy = self.root / "atomic-v4.db"
        self.make_v4_with_duplicate_occurrences(legacy)
        with patch("pulsecli.database._migration_5", side_effect=RuntimeError("injected v5 migration failure")):
            with self.assertRaises(PulseDatabaseError):
                with get_connection(legacy):
                    pass
        with closing(sqlite3.connect(legacy)) as raw:
            self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertEqual(raw.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], 4)
            columns = {row[1] for row in raw.execute("PRAGMA table_info(scheduled_sessions)")}
            self.assertNotIn("identity_conflict", columns)
        backups = list(self.root.glob("atomic-v4.pre-migration-v4-*.db"))
        self.assertEqual(len(backups), 1)
        from pulsecli.database import _validate_database_file
        self.assertEqual(_validate_database_file(backups[0]), 4)

    def test_quarantined_v4_duplicates_survive_backup_restore(self):
        legacy = self.root / "ambiguous-v4.db"
        backup = self.root / "ambiguous-backup.db"
        restored = self.root / "ambiguous-restored.db"
        _, _, ids = self.make_v4_with_duplicate_occurrences(legacy)
        with get_connection(legacy):
            pass
        backup_database(legacy, backup)
        restore_database(backup, restored, keep_current=False)
        with get_connection(restored) as con:
            found = [(int(row["id"]), int(row["identity_conflict"])) for row in con.execute("SELECT id,identity_conflict FROM scheduled_sessions ORDER BY id")]
            self.assertEqual(found, [(ids[0], 1), (ids[1], 1)])

    def test_unquarantined_duplicate_is_rejected_by_backup_validation(self):
        backup = self.root / "invalid-dup-backup.db"
        with self.open() as con:
            first = add_additional_session(con, "Mathematics", scheduled_on=self.start, starts_at="09:00", ends_at="10:00")
            second = add_additional_session(con, "Mathematics", scheduled_on=self.start + timedelta(days=1), starts_at="09:00", ends_at="10:00")
            # Mark both as legacy candidates before introducing the duplicate identity.
            con.execute("UPDATE scheduled_sessions SET identity_conflict=1 WHERE id IN (?,?)", (first, second))
            con.execute("UPDATE scheduled_sessions SET scheduled_on=? WHERE id=?", (self.start.isoformat(), second))
        # A complete marker is a valid, preserved quarantine; no duplicate is represented as trusted.
        backup_database(self.db, backup)
        self.assertTrue(backup.exists())
        with closing(sqlite3.connect(self.db)) as raw:
            raw.execute("UPDATE scheduled_sessions SET identity_conflict=0 WHERE id=?", (second,))
            raw.commit()
        bad = self.root / "bad-unquarantined.db"
        with self.assertRaises(PulseDatabaseError):
            backup_database(self.db, bad)
        self.assertFalse(bad.exists())

    def test_unquarantined_duplicate_in_restore_source_cannot_replace_active_database(self):
        backup = self.root / "tampered-backup.db"
        backup_database(self.db, backup)
        with closing(sqlite3.connect(backup)) as con:
            con.execute("""INSERT INTO scheduled_sessions
                (semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,origin,status,identity_conflict)
                VALUES (?,?,'class',?,'09:00','10:00','additional','scheduled',1)""",
                (self.semester_id, self.subject_id, self.start.isoformat()))
            con.execute("""INSERT INTO scheduled_sessions
                (semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,origin,status,identity_conflict)
                VALUES (?,?,'class',?,'09:00','10:00','additional','scheduled',0)""",
                (self.semester_id, self.subject_id, (self.start + timedelta(days=1)).isoformat()))
            con.execute("UPDATE scheduled_sessions SET scheduled_on=? WHERE id=(SELECT MAX(id) FROM scheduled_sessions)",
                        (self.start.isoformat(),))
            con.commit()
        before = self.db.read_bytes()
        with self.assertRaisesRegex(PulseDatabaseError, "duplicate physical identities"):
            restore_database(backup, self.db)
        self.assertEqual(self.db.read_bytes(), before)

    def test_rescheduling_one_quarantined_candidate_unblocks_the_survivor(self):
        legacy = self.root / "ambiguous-v4-reschedule.db"
        _, _, ids = self.make_v4_with_duplicate_occurrences(legacy)
        with get_connection(legacy) as con:
            replacement = reschedule_session(
                con, ids[0], scheduled_on=self.start + timedelta(days=2),
                starts_at="11:00", ends_at="12:00",
            )
            remaining = con.execute(
                "SELECT identity_conflict FROM scheduled_sessions WHERE id=?", (ids[1],)
            ).fetchone()[0]
            self.assertEqual(int(remaining), 0)
            self.assertGreater(replacement, max(ids))

    def test_forecast_suppresses_quarantined_duplicate_identity(self):
        with self.open() as con:
            one = add_additional_session(con, "Mathematics", scheduled_on=self.start,
                                         starts_at="09:00", ends_at="10:00")
            two = add_additional_session(con, "Mathematics", scheduled_on=self.start + timedelta(days=1),
                                         starts_at="09:00", ends_at="10:00")
            con.execute("UPDATE scheduled_sessions SET scheduled_on=?,identity_conflict=1 WHERE id=?", (self.start.isoformat(), one))
            con.execute("UPDATE scheduled_sessions SET identity_conflict=1 WHERE id=?", (two,))
            result = build_forecast(con, self.semester_id, today=self.today, subject_id=self.subject_id)
            self.assertFalse(result.definitive)
            self.assertEqual(set(result.review_ids["duplicate_schedule_identity"]), {one, two})
            self.assertEqual(result.remaining, 0)


class SemesterBoundaryIntegrityTests(M02R1Case):
    def _past_semester(self, name="Past", start_delta=40, end_delta=20):
        first = self.today - timedelta(days=start_delta)
        last = self.today - timedelta(days=end_delta)
        with self.open() as con:
            sid = add_semester(con, name, first, last)
            subject = add_subject(con, name + " Subject", semester_name=name)
        return sid, first, last, subject

    def test_new_attendance_before_and_after_dated_semester_is_rejected(self):
        sid, first, last, subject = self._past_semester()
        with self.open() as con:
            with self.assertRaisesRegex(ValueError, "semester boundaries"):
                log_attendance(con, "Past Subject", "attended", occurred_on=first - timedelta(days=1))
            with self.assertRaisesRegex(ValueError, "semester boundaries"):
                log_attendance(con, "Past Subject", "attended", occurred_on=last + timedelta(days=1))

    def test_semester_start_and_end_dates_are_inclusive(self):
        sid, first, last, subject = self._past_semester()
        with self.open() as con:
            first_id = log_attendance(con, "Past Subject", "attended", occurred_on=first)
            last_id = log_attendance(con, "Past Subject", "skipped", occurred_on=last)
            self.assertNotEqual(first_id, last_id)
            summary = summarize_attendance(con, subject)
            self.assertEqual((summary.total, summary.attended, summary.skipped), (2, 1, 1))

    def test_edit_uses_historical_snapshot_not_subject_current_assignment(self):
        sid, first, last, subject = self._past_semester("Snapshot A", 50, 30)
        second_start = first + timedelta(days=5)
        second_end = last + timedelta(days=5)
        with self.open() as con:
            add_semester(con, "Snapshot B", second_start, second_end)
            record = log_attendance(con, "Snapshot A Subject", "attended", occurred_on=first)
            update_subject(con, "Snapshot A Subject", semester_name="Snapshot B")
            # This date remains in historical A but lies before B's start.
            edit_attendance(con, record, occurred_on=first + timedelta(days=1))
            with self.assertRaisesRegex(ValueError, "semester boundaries"):
                edit_attendance(con, record, occurred_on=first - timedelta(days=1))

    def test_out_of_semester_legacy_record_is_preserved_and_quarantined(self):
        legacy = self.root / "legacy-out-of-range-v3.db"
        raw = _connect(legacy)
        try:
            raw.execute("BEGIN")
            raw.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            for version, migration in enumerate((_migration_1, _migration_2, _migration_3), 1):
                migration(raw)
                raw.execute("INSERT INTO schema_migrations(version,name) VALUES (?,?)", (version, MIGRATION_NAMES[version]))
                raw.execute(f"PRAGMA user_version={version}")
            sid = add_semester(raw, "Old Semester", self.today - timedelta(days=30), self.today - timedelta(days=20))
            subject_id = add_subject(raw, "Old Maths", semester_name="Old Semester")
            raw.execute("INSERT INTO attendance(id,subject_id,kind,status,occurred_on,note,semester_id,session_number) VALUES (71,?,'class','attended',?,'legacy',?,1)",
                        (subject_id, (self.today - timedelta(days=31)).isoformat(), sid))
            raw.commit()
        finally:
            raw.close()
        with get_connection(legacy) as con:
            row = con.execute("SELECT id,semester_id FROM attendance WHERE id=71").fetchone()
            self.assertEqual((int(row["id"]), int(row["semester_id"])), (71, sid))
            quality = attendance_data_quality(con)
            self.assertIn(71, quality["out_of_semester_ids"])
            summary = summarize_attendance(con, subject_id)
            self.assertEqual(summary.total, 0)
            self.assertEqual(summary.out_of_semester_records, 1)
            forecast = build_forecast(con, sid, today=self.today, subject_id=subject_id)
            self.assertFalse(forecast.definitive)
            self.assertEqual(forecast.attended, 0)

    def test_legacy_range_can_be_corrected_explicitly_then_forecasted(self):
        first = self.today - timedelta(days=50)
        last = self.today - timedelta(days=40)
        with self.open() as con:
            wrong = add_semester(con, "Wrong Range", self.today - timedelta(days=80), self.today - timedelta(days=60))
            right = add_semester(con, "Correct Range", first, last)
            subject = add_subject(con, "Correction Subject", semester_name="Wrong Range")
            record = con.execute("INSERT INTO attendance(subject_id,semester_id,kind,status,occurred_on,note,session_number) VALUES (?,?, 'class','attended',?,'review',1)",
                                 (subject, wrong, first.isoformat())).lastrowid
            result = build_forecast(con, wrong, today=self.today, subject_id=subject)
            self.assertFalse(result.definitive)
            reconcile_attendance_semester(con, int(record), right)
            update_subject(con, "Correction Subject", semester_name="Correct Range")
            from pulsecli.timetable import generate_timetable
            generate_timetable(con, right)
            corrected = build_forecast(con, right, today=self.today, subject_id=subject)
            self.assertTrue(corrected.definitive)
            self.assertEqual((corrected.attended, corrected.completed), (1, 1))

    def test_dashboard_shows_out_of_semester_review_and_suppresses_all_clear(self):
        first = self.today - timedelta(days=30)
        last = self.today - timedelta(days=20)
        with self.open() as con:
            sid = add_semester(con, "Dashboard Range", first, last)
            subject_id = add_subject(con, "Dashboard Maths", semester_name="Dashboard Range")
            con.execute("INSERT INTO attendance(subject_id,semester_id,kind,status,occurred_on,note,session_number) VALUES (?,?, 'class','attended',?,'legacy',1)",
                        (subject_id, sid, (first - timedelta(days=1)).isoformat()))
            stats = build_weekly_stats(con, days=7, today=self.today)
        output = StringIO()
        render_dashboard(Console(file=output, width=180, force_terminal=False, color_system=None), stats)
        rendered = output.getvalue()
        self.assertIn("outside recorded-semester boundary", rendered)
        self.assertNotIn("Attendance warnings  None", rendered)

    def test_undated_legacy_semester_remains_supported(self):
        with self.open() as con:
            add_semester(con, "Undated Legacy")
            add_subject(con, "Undated Maths", semester_name="Undated Legacy")
            record = log_attendance(con, "Undated Maths", "attended", occurred_on=self.today - timedelta(days=1))
            self.assertGreater(record, 0)


class ScopedCoverageTests(M02R1Case):
    def test_unrelated_physics_rule_does_not_suppress_mathematics_scope(self):
        with self.open() as con:
            add_subject(con, "Physics", semester_name="R1 Semester")
            add_rule(con, "Mathematics", weekday=self.weekday, starts_at="09:00", ends_at="10:00", kind="class")
            add_rule(con, "Mathematics", weekday=self.weekday, starts_at="10:00", ends_at="11:00", kind="lab")
            generate_timetable(con, self.semester_id)
            math = con.execute("SELECT id FROM subjects WHERE name='Mathematics'").fetchone()[0]
            physics = con.execute("SELECT id FROM subjects WHERE name='Physics'").fetchone()[0]
            add_rule(con, "Physics", weekday=self.weekday, starts_at="12:00", ends_at="13:00")
            self.assertTrue(get_generation_status(con, self.semester_id, subject_id=math, kind="class")[0])
            self.assertTrue(get_generation_status(con, self.semester_id, subject_id=math, kind="lab")[0])
            self.assertFalse(get_generation_status(con, self.semester_id)[0])
            self.assertFalse(build_forecast(con, self.semester_id, today=self.today, subject_id=physics).definitive)

    def test_unrelated_kind_change_does_not_suppress_requested_category(self):
        with self.open() as con:
            add_rule(con, "Mathematics", weekday=self.weekday, starts_at="09:00", ends_at="10:00", kind="class")
            generate_timetable(con, self.semester_id)
            add_rule(con, "Mathematics", weekday=self.weekday, starts_at="10:00", ends_at="11:00", kind="lab")
            self.assertTrue(get_generation_status(con, self.semester_id, subject_id=self.subject_id, kind="class")[0])
            self.assertFalse(get_generation_status(con, self.semester_id, subject_id=self.subject_id, kind="lab")[0])

    def test_relevant_rule_change_and_missing_occurrence_invalidate_scope(self):
        with self.open() as con:
            add_rule(con, "Mathematics", weekday=self.weekday, starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            row = con.execute("SELECT id FROM scheduled_sessions LIMIT 1").fetchone()
            con.execute("DELETE FROM scheduled_sessions WHERE id=?", (row[0],))
            ok, reason = get_generation_status(con, self.semester_id, subject_id=self.subject_id, kind="class")
            self.assertFalse(ok)
            self.assertIn("missing the occurrence", reason)
            add_rule(con, "Mathematics", weekday=self.weekday, starts_at="11:00", ends_at="12:00", kind="class")
            self.assertFalse(get_generation_status(con, self.semester_id, subject_id=self.subject_id, kind="class")[0])

    def test_intentionally_empty_generated_scope_is_complete_no_data(self):
        with self.open() as con:
            generate_timetable(con, self.semester_id)
            self.assertTrue(get_generation_status(con, self.semester_id, subject_id=self.subject_id, kind="class")[0])
            result = build_forecast(con, self.semester_id, today=self.today, subject_id=self.subject_id, kind="class")
            self.assertTrue(result.definitive)
            self.assertTrue(result.math.no_data)


class ReadOnlyForecastCliTests(M02R1Case):
    def setUp(self):
        super().setUp()
        self.runner = CliRunner()

    def invoke(self, db, *args):
        return self.runner.invoke(app, ["--db", str(db), *args])

    def test_missing_database_forecast_does_not_create_file(self):
        missing = self.root / "never-created.db"
        result = self.invoke(missing, "forecast")
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("init", result.stdout)
        self.assertFalse(missing.exists())

    def test_v3_database_is_not_migrated_by_forecast(self):
        old = self.root / "old-v3.db"
        con = _connect(old)
        try:
            con.execute("BEGIN")
            con.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            for version, migration in enumerate((_migration_1, _migration_2, _migration_3), 1):
                migration(con)
                con.execute("INSERT INTO schema_migrations(version,name) VALUES (?,?)", (version, MIGRATION_NAMES[version]))
                con.execute(f"PRAGMA user_version={version}")
            con.commit()
        finally:
            con.close()
        before = old.read_bytes()
        result = self.invoke(old, "forecast")
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("explicitly", result.stdout)
        self.assertEqual(old.read_bytes(), before)
        with closing(sqlite3.connect(old)) as raw:
            self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_successful_forecast_and_scenario_preserve_database_bytes(self):
        with self.open() as con:
            generate_timetable(con, self.semester_id)
        before = self.db.read_bytes()
        result = self.invoke(self.db, "forecast", "--semester", "R1 Semester")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertEqual(self.db.read_bytes(), before)
        result = self.invoke(self.db, "forecast", "scenario", "Mathematics", "--semester", "R1 Semester", "--attend", "0", "--skip", "0")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertEqual(self.db.read_bytes(), before)

    def test_invalid_scenario_remains_read_only(self):
        with self.open() as con:
            add_additional_session(con, "Mathematics", scheduled_on=self.start,
                                   starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id) if con.execute("SELECT COUNT(*) FROM timetable_rules").fetchone()[0] else None
        before = self.db.read_bytes()
        result = self.invoke(self.db, "forecast", "scenario", "Mathematics", "--semester", "R1 Semester", "--attend", "5", "--skip", "5")
        self.assertNotEqual(result.exit_code, 0)
        self.assertEqual(self.db.read_bytes(), before)

    def test_unsupported_schema_is_not_modified(self):
        unsupported = self.root / "future.db"
        with closing(sqlite3.connect(unsupported)) as raw:
            raw.execute("PRAGMA user_version=99")
            raw.commit()
        before = unsupported.read_bytes()
        result = self.invoke(unsupported, "forecast")
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("newer", result.stdout)
        self.assertEqual(unsupported.read_bytes(), before)


class LiteralRichRenderingTests(M02R1Case):
    def setUp(self):
        super().setUp()
        self.runner = CliRunner()

    def invoke(self, *args):
        return self.runner.invoke(app, ["--db", str(self.db), *args])

    def test_forecast_scenario_renders_unmatched_markup_name_literally(self):
        with self.open() as con:
            add_subject(con, "[/bold]", semester_name="R1 Semester")
            generate_timetable(con, self.semester_id)
        result = self.invoke("forecast", "scenario", "[/bold]", "--semester", "R1 Semester", "--attend", "0", "--skip", "0")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("[/bold]", result.stdout)
        self.assertNotIn("MarkupError", result.stdout)

    def test_valid_markup_looking_subject_and_semester_names_are_literal(self):
        with self.open() as con:
            add_semester(con, "[bold]Semester[/bold]", self.start, self.end)
            add_subject(con, "[bold]Physics[/bold]", semester_name="[bold]Semester[/bold]")
            generate_timetable(con, self.semester_id)
        result = self.invoke("forecast", "scenario", "[bold]Physics[/bold]", "--semester", "[bold]Semester[/bold]", "--attend", "0", "--skip", "0")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("[bold]Physics[/bold]", result.stdout)

    def test_cancellation_reason_is_rendered_literally(self):
        with self.open() as con:
            occurrence = add_additional_session(
                con, "Mathematics", scheduled_on=self.start,
                starts_at="09:00", ends_at="10:00",
            )
            cancel_session(con, occurrence, "[bold]Cancelled Ω[/bold] [/unknown]")
        output = StringIO()
        with patch("pulsecli.cli.console", Console(file=output, width=220, force_terminal=False, color_system=None)):
            result = self.invoke("timetable", "session", "list", "--semester", "R1 Semester")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("[bold]Cancelled Ω[/bold] [/unknown]", output.getvalue())

    def test_room_note_and_holiday_label_are_rendered_literally(self):
        with self.open() as con:
            add_additional_session(con, "Mathematics", scheduled_on=self.start,
                                   starts_at="09:00", ends_at="10:00",
                                   room="[bold]Lab Ω[/bold]", note="[/italic] [x]")
            add_holiday(con, self.semester_id, self.start + timedelta(days=1), "[/bold] [underline]No class")
        output = StringIO()
        wide_console = Console(file=output, width=220, force_terminal=False, color_system=None)
        with patch("pulsecli.cli.console", wide_console):
            result = self.invoke("timetable", "session", "list", "--semester", "R1 Semester")
        self.assertEqual(result.exit_code, 0, result.stdout)
        rendered = output.getvalue()
        self.assertIn("[bold]Lab Ω[/bold]", rendered)
        self.assertIn("[/italic] [x]", rendered)
        output = StringIO()
        with patch("pulsecli.cli.console", Console(file=output, width=220, force_terminal=False, color_system=None)):
            holiday = self.invoke("timetable", "holiday", "list", "--semester", "R1 Semester")
        self.assertEqual(holiday.exit_code, 0, holiday.stdout)
        self.assertIn("[/bold] [underline]No class", output.getvalue())


if __name__ == "__main__":
    unittest.main()
