"""PULSE-M02 schema, timetable, linking, and forecast regression tests."""
from __future__ import annotations

import itertools
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from datetime import date, timedelta
from pathlib import Path

from contextlib import closing

from pulsecli.academics import add_semester, update_subject
from pulsecli.attendance import (
    add_subject, delete_attendance, edit_attendance, link_attendance_to_scheduled_session,
    log_attendance, reconcile_attendance_semester,
)
from pulsecli.database import (
    PulseDatabaseError, _connect, _migration_1, _migration_2, _migration_3,
    backup_database, get_connection, restore_database, schema_status,
)
from pulsecli.forecast import build_forecast, calculate_forecast, calculate_scenario
from pulsecli.timetable import (
    add_additional_session, add_holiday, add_rule, cancel_session, disable_rule,
    edit_rule, generate_timetable, get_generation_status, reschedule_session,
    scheduled_sessions,
)
from pulsecli.timetable_validation import parse_hhmm, parse_iso_date, validate_weekday


class M02Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "m02.db"
        self.today = date.today()
        self.week_start = self.today - timedelta(days=self.today.weekday())
        self.week_end = self.week_start + timedelta(days=6)
        with get_connection(self.db) as con:
            self.semester_id = add_semester(con, "M02 Test Semester", self.week_start, self.week_end)
            self.subject_id = add_subject(con, "Mathematics", semester_name="M02 Test Semester")

    def tearDown(self):
        self.tmp.cleanup()

    def add_weekday_rule(self, *, weekday=None, kind="class", start="09:00", end="10:00", name="Mathematics"):
        return add_rule(
            self._con, name, weekday=weekday or self.week_start.isoweekday(),
            starts_at=start, ends_at=end, kind=kind,
        )

    def _open(self):
        return get_connection(self.db)

    def _extend_semester_through(self, connection, day):
        """Keep tomorrow-based tests valid when the host date is Sunday."""
        row = connection.execute("SELECT ends_on FROM semesters WHERE id=?", (self.semester_id,)).fetchone()
        if row and row[0] is not None and day.isoformat() > str(row[0]):
            connection.execute("UPDATE semesters SET ends_on=? WHERE id=?", (day.isoformat(), self.semester_id))



class TimetableValidationTests(M02Case):
    def test_canonical_date_and_leap_year_boundaries(self):
        self.assertEqual(parse_iso_date("2024-02-29"), date(2024, 2, 29))
        for value in ("2024-02-30", "2023-02-29", "2024-2-09", "2024-02-09 ", "09/02/2024"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_iso_date(value)

    def test_canonical_hhmm_and_overnight_rejection(self):
        self.assertEqual(parse_hhmm("09:05").hour, 9)
        for value in ("9:05", "24:00", "12:60", "12:00 ", "noon"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_hhmm(value)
        with self.assertRaisesRegex(ValueError, "ISO integer"):
            validate_weekday(0)
        with self.assertRaisesRegex(ValueError, "overnight"):
            from pulsecli.timetable_validation import validate_time_range
            validate_time_range("23:00", "01:00")

    def test_rule_requires_dated_semester_and_inclusive_boundaries(self):
        with self._open() as con:
            add_semester(con, "Undated")
            add_subject(con, "Undated Subject", semester_name="Undated")
            with self.assertRaisesRegex(ValueError, "semester start and end dates"):
                add_rule(con, "Undated Subject", weekday=1, starts_at="09:00", ends_at="10:00")
            with self.assertRaisesRegex(ValueError, "inclusive semester"):
                add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00",
                         active_from=self.week_start - timedelta(days=1), active_through=self.week_end)
            with self.assertRaisesRegex(ValueError, "inclusive semester"):
                add_additional_session(con, "Mathematics", scheduled_on=self.week_end + timedelta(days=1),
                                       starts_at="09:00", ends_at="10:00")

    def test_duplicate_rule_is_rejected_but_multiple_distinct_same_day_rules_are_allowed(self):
        with self._open() as con:
            rid, warnings = add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00", kind="class")
            self.assertGreater(rid, 0)
            self.assertEqual(warnings, [])
            with self.assertRaisesRegex(ValueError, "exact timetable rule"):
                add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00", kind="class")
            lab_id, _ = add_rule(con, "Mathematics", weekday=1, starts_at="10:00", ends_at="12:00", kind="lab")
            self.assertNotEqual(rid, lab_id)

    def test_overlapping_rule_returns_warning_instead_of_prohibition(self):
        with self._open() as con:
            add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="11:00")
            second, warnings = add_rule(con, "Mathematics", weekday=1, starts_at="10:00", ends_at="12:00", kind="lab")
            self.assertGreater(second, 0)
            self.assertTrue(any("Overlaps" in warning for warning in warnings))

    def test_monday_sunday_and_leap_week_generation_is_inclusive(self):
        # A compact dedicated range includes the 2024 leap day and both ISO week edges.
        with self._open() as con:
            semester = add_semester(con, "Leap Semester", date(2024, 2, 26), date(2024, 3, 3))
            subject = add_subject(con, "Physics", semester_name="Leap Semester")
            add_rule(con, "Physics", weekday=1, starts_at="08:00", ends_at="09:00")
            add_rule(con, "Physics", weekday=7, starts_at="08:00", ends_at="09:00", kind="lab")
            result = generate_timetable(con, semester)
            rows = scheduled_sessions(con, semester_id=semester)
            self.assertEqual(result["total"], 2)
            self.assertEqual({row["scheduled_on"] for row in rows}, {"2024-02-26", "2024-03-03"})
            self.assertEqual({row["kind"] for row in rows}, {"class", "lab"})
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 0)

    def test_generation_is_idempotent_and_occurrence_ids_stable(self):
        with self._open() as con:
            add_rule(con, "Mathematics", weekday=self.week_start.isoweekday(), starts_at="09:00", ends_at="10:00")
            first = generate_timetable(con, self.semester_id)
            ids_before = [int(row[0]) for row in con.execute("SELECT id FROM scheduled_sessions ORDER BY id")]
            second = generate_timetable(con, self.semester_id)
            ids_after = [int(row[0]) for row in con.execute("SELECT id FROM scheduled_sessions ORDER BY id")]
            self.assertGreater(first["inserted"], 0)
            self.assertEqual(second["inserted"], 0)
            self.assertEqual(ids_before, ids_after)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 0)

    def test_coverage_fingerprint_becomes_stale_after_rule_add(self):
        with self._open() as con:
            add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            self.assertTrue(get_generation_status(con, self.semester_id)[0])
            add_rule(con, "Mathematics", weekday=2, starts_at="09:00", ends_at="10:00", kind="lab")
            ok, reason = get_generation_status(con, self.semester_id)
            self.assertFalse(ok)
            self.assertIn("stale", reason)

    def test_rule_edit_and_disable_after_materialization_are_rejected(self):
        with self._open() as con:
            rule_id, _ = add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            with self.assertRaisesRegex(ValueError, "materialized"):
                edit_rule(con, rule_id, starts_at="10:00")
            with self.assertRaisesRegex(ValueError, "materialized"):
                disable_rule(con, rule_id)

    def test_holiday_before_generation_materializes_cancelled_occurrences(self):
        with self._open() as con:
            add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00")
            holiday_id, affected = add_holiday(con, self.semester_id, self.week_start, "Holiday")
            self.assertGreater(holiday_id, 0)
            self.assertEqual(affected, [])
            generate_timetable(con, self.semester_id)
            row = con.execute("SELECT status,cancellation_reason FROM scheduled_sessions WHERE scheduled_on=?", (self.week_start.isoformat(),)).fetchone()
            self.assertEqual(tuple(row), ("cancelled", "holiday"))

    def test_holiday_after_generation_cancels_occurrences_but_not_completed(self):
        with self._open() as con:
            rule_id, _ = add_rule(con, "Mathematics", weekday=self.week_start.isoweekday(), starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            occurrence = con.execute("SELECT id FROM scheduled_sessions WHERE rule_id=? ORDER BY id LIMIT 1", (rule_id,)).fetchone()
            holiday_id, cancelled = add_holiday(con, self.semester_id, self.week_start, "Holiday")
            self.assertIn(int(occurrence[0]), cancelled)
            self.assertEqual(con.execute("SELECT status FROM scheduled_sessions WHERE id=?", (occurrence[0],)).fetchone()[0], "cancelled")
            # Idempotent generation must preserve the cancellation.
            generate_timetable(con, self.semester_id)
            self.assertEqual(con.execute("SELECT status FROM scheduled_sessions WHERE id=?", (occurrence[0],)).fetchone()[0], "cancelled")

    def test_holiday_conflicting_with_linked_attendance_is_rejected(self):
        with self._open() as con:
            rule_id, _ = add_rule(con, "Mathematics", weekday=self.week_start.isoweekday(), starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            session = con.execute("SELECT id,scheduled_on FROM scheduled_sessions WHERE rule_id=? ORDER BY id LIMIT 1", (rule_id,)).fetchone()
            # Only the actual current week Monday or earlier can be a completed date.
            if date.fromisoformat(session["scheduled_on"]) <= date.today():
                record_id = log_attendance(con, "Mathematics", "attended", occurred_on=date.fromisoformat(session["scheduled_on"]), scheduled_session_id=int(session["id"]))
                with self.assertRaisesRegex(ValueError, "conflicts with completed linked"):
                    add_holiday(con, self.semester_id, session["scheduled_on"], "Conflicting holiday")
                self.assertIsNotNone(con.execute("SELECT scheduled_session_id FROM attendance WHERE id=?", (record_id,)).fetchone()[0])

    def test_reschedule_is_atomic_and_preserves_original_occurrence(self):
        with self._open() as con:
            rule_id, _ = add_rule(con, "Mathematics", weekday=self.week_start.isoweekday(), starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            old = con.execute("SELECT * FROM scheduled_sessions WHERE rule_id=? ORDER BY id LIMIT 1", (rule_id,)).fetchone()
            replacement_date = min(self.week_end, date.fromisoformat(old["scheduled_on"]) + timedelta(days=1))
            if replacement_date == date.fromisoformat(old["scheduled_on"]):
                replacement_date = date.fromisoformat(old["scheduled_on"]) + timedelta(days=1)
                add_semester(con, "Second", replacement_date, replacement_date + timedelta(days=7))
            replacement_id = reschedule_session(con, int(old["id"]), scheduled_on=replacement_date, starts_at="11:00", ends_at="12:00", reason="Lab moved")
            original = con.execute("SELECT status,cancellation_reason FROM scheduled_sessions WHERE id=?", (old["id"],)).fetchone()
            replacement = con.execute("SELECT origin,replaces_session_id,status FROM scheduled_sessions WHERE id=?", (replacement_id,)).fetchone()
            self.assertEqual(tuple(original), ("cancelled", "rescheduled"))
            self.assertEqual(tuple(replacement), ("rescheduled", int(old["id"]), "scheduled"))
            with self.assertRaisesRegex(ValueError, "already has a replacement"):
                reschedule_session(con, int(old["id"]), scheduled_on=replacement_date, starts_at="13:00", ends_at="14:00")

    def test_additional_session_does_not_modify_rules(self):
        with self._open() as con:
            rule_id, _ = add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00")
            before = con.execute("SELECT COUNT(*) FROM timetable_rules").fetchone()[0]
            tomorrow = self.today + timedelta(days=1)
            self._extend_semester_through(con, tomorrow)
            occurrence_id = add_additional_session(con, "Mathematics", scheduled_on=tomorrow, starts_at="12:00", ends_at="13:00", kind="lab")
            self.assertGreater(occurrence_id, 0)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM timetable_rules").fetchone()[0], before)
            self.assertEqual(con.execute("SELECT origin FROM scheduled_sessions WHERE id=?", (occurrence_id,)).fetchone()[0], "additional")

    def test_cancelled_occurrences_do_not_count_as_remaining(self):
        with self._open() as con:
            # Create one future occurrence in the semester and cancel it.
            future_day = self.today + timedelta(days=1)
            semester = add_semester(con, "Forecast Semester", self.today, self.today + timedelta(days=3))
            subject = add_subject(con, "Forecast Subject", semester_name="Forecast Semester")
            occurrence = add_additional_session(con, "Forecast Subject", semester_id=semester, scheduled_on=future_day, starts_at="09:00", ends_at="10:00")
            cancel_session(con, occurrence, "Instructor unavailable")
            # Add an empty timetable generation row for complete coverage.
            generate_timetable(con, semester)
            result = build_forecast(con, semester, today=self.today, subject_id=subject)
            self.assertEqual(result.remaining, 0)
            self.assertTrue(result.definitive)


class AttendanceScheduleLinkTests(M02Case):
    def _generated(self, con):
        rule, _ = add_rule(con, "Mathematics", weekday=self.today.isoweekday(), starts_at="09:00", ends_at="10:00")
        generate_timetable(con, self.semester_id)
        return con.execute("SELECT * FROM scheduled_sessions WHERE rule_id=? AND scheduled_on=?", (rule, self.today.isoformat())).fetchone()

    def test_completed_attendance_links_to_matching_occurrence(self):
        with self._open() as con:
            occurrence = self._generated(con)
            record = log_attendance(con, "Mathematics", "attended", scheduled_session_id=int(occurrence["id"]))
            self.assertEqual(con.execute("SELECT scheduled_session_id FROM attendance WHERE id=?", (record,)).fetchone()[0], occurrence["id"])

    def test_duplicate_occurrence_link_is_rejected(self):
        with self._open() as con:
            occurrence = self._generated(con)
            log_attendance(con, "Mathematics", "attended", scheduled_session_id=int(occurrence["id"]))
            with self.assertRaisesRegex(ValueError, "already has a linked"):
                log_attendance(con, "Mathematics", "skipped", session_number=2, scheduled_session_id=int(occurrence["id"]))

    def test_manual_attendance_can_be_linked_without_duplicate_row(self):
        with self._open() as con:
            occurrence = self._generated(con)
            record = log_attendance(con, "Mathematics", "attended", occurred_on=self.today)
            before = con.execute("SELECT COUNT(*) FROM attendance").fetchone()[0]
            link_attendance_to_scheduled_session(con, record, int(occurrence["id"]))
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], before)
            self.assertEqual(con.execute("SELECT scheduled_session_id FROM attendance WHERE id=?", (record,)).fetchone()[0], occurrence["id"])

    def test_link_mismatch_and_cancelled_occurrence_are_rejected(self):
        with self._open() as con:
            occurrence = self._generated(con)
            with self.assertRaisesRegex(ValueError, "exactly match"):
                log_attendance(con, "Mathematics", "attended", occurred_on=self.today - timedelta(days=1), scheduled_session_id=int(occurrence["id"]))
            record = log_attendance(con, "Mathematics", "attended", occurred_on=self.today)
            cancel_session(con, int(occurrence["id"]), "Cancelled")
            with self.assertRaisesRegex(ValueError, "cancelled"):
                link_attendance_to_scheduled_session(con, record, int(occurrence["id"]))

    def test_linked_attendance_edit_requires_explicit_unlink(self):
        with self._open() as con:
            occurrence = self._generated(con)
            record = log_attendance(con, "Mathematics", "attended", scheduled_session_id=int(occurrence["id"]))
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                edit_attendance(con, record, occurred_on=self.today - timedelta(days=1))
            edit_attendance(con, record, occurred_on=self.today - timedelta(days=1), unlink_scheduled_session=True)
            self.assertIsNone(con.execute("SELECT scheduled_session_id FROM attendance WHERE id=?", (record,)).fetchone()[0])

    def test_explicit_semester_reconciliation_is_required_for_unknown_history(self):
        with self._open() as con:
            record = log_attendance(con, "Mathematics", "attended", occurred_on=self.today)
            con.execute("UPDATE attendance SET semester_id=NULL WHERE id=?", (record,))
            reconcile_attendance_semester(con, record, self.semester_id)
            self.assertEqual(con.execute("SELECT semester_id FROM attendance WHERE id=?", (record,)).fetchone()[0], self.semester_id)


class ForecastMathTests(unittest.TestCase):
    def test_exhaustive_finite_domain_matches_brute_force(self):
        # Independent search over every modeled future-attendance count.
        for attended in range(0, 12):
            for completed in range(attended, 13):
                for remaining in range(0, 9):
                    for target in range(1, 100):
                        result = calculate_forecast(attended, completed, remaining, target)
                        if completed + remaining == 0:
                            self.assertTrue(result.no_data)
                            continue
                        # Search beyond N as well: an unreachable target still
                        # reports the mathematical number required (which may
                        # exceed the available sessions).
                        brute_required = next(
                            x for x in itertools.count()
                            if (attended + x) * 100 >= target * (completed + remaining)
                        )
                        self.assertEqual(result.required_future_attended, brute_required)
                        reachable = brute_required <= remaining
                        self.assertEqual(result.reachable, reachable)
                        self.assertEqual(result.maximum_absence_buffer, remaining - brute_required if reachable else None)

    def test_large_integer_threshold_uses_exact_cross_products(self):
        attended = 10**18 + 17
        completed = attended + 10**18
        remaining = 10**18 + 999
        result = calculate_forecast(attended, completed, remaining, 85)
        numerator = 85 * (completed + remaining) - 100 * attended
        expected = max(0, (numerator + 99) // 100)
        self.assertEqual(result.required_future_attended, expected)

    def test_scenario_models_only_explicit_outcomes_and_partial_label(self):
        result = calculate_scenario(8, 10, 6, 85, future_attended=3, future_skipped=1)
        self.assertTrue(result.partial)
        self.assertEqual(result.unmodeled_remaining, 2)
        self.assertEqual(result.projected_total, 14)
        self.assertEqual(result.projected_attended, 11)
        self.assertFalse(result.meets_target)

    def test_unreachable_target_has_no_absence_buffer(self):
        result = calculate_forecast(0, 5, 2, 99)
        self.assertFalse(result.reachable)
        self.assertIsNone(result.maximum_absence_buffer)
        self.assertGreater(result.required_future_attended, result.remaining)

    def test_invalid_count_and_target_types_are_rejected(self):
        for values in ((True, 1, 2, 85), (1, 1.5, 2, 85), (-1, 1, 2, 85), (2, 1, 2, 85), (0, 0, 0, 100)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                calculate_forecast(*values)


class ForecastDataQualityTests(M02Case):
    def test_forecast_read_only_and_no_data_state(self):
        with self._open() as con:
            generate_timetable(con, self.semester_id)
            before = con.total_changes
            result = build_forecast(con, self.semester_id, today=self.week_start - timedelta(days=1))
            self.assertTrue(result.math.no_data)
            self.assertEqual(con.total_changes, before)

    def test_future_scheduled_occurrences_are_remaining_but_today_is_pending(self):
        with self._open() as con:
            # One occurrence today and another tomorrow, using distinct additional sessions.
            self._extend_semester_through(con, self.today + timedelta(days=1))
            for day, start in ((self.today, "09:00"), (self.today + timedelta(days=1), "11:00")):
                add_additional_session(con, "Mathematics", scheduled_on=day, starts_at=start,
                                       ends_at="10:00" if start == "09:00" else "12:00")
            generate_timetable(con, self.semester_id)
            result = build_forecast(con, self.semester_id, today=self.today, subject_id=self.subject_id)
            self.assertEqual(result.remaining, 1)
            self.assertFalse(result.definitive)
            self.assertTrue(result.review_ids.get("pending_today_occurrences"))

    def test_past_unlinked_occurrence_blocks_definitive_forecast(self):
        with self._open() as con:
            add_additional_session(con, "Mathematics", scheduled_on=self.week_start, starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            result = build_forecast(con, self.semester_id, today=self.week_end, subject_id=self.subject_id)
            self.assertFalse(result.definitive)
            self.assertTrue(result.review_ids.get("past_unlinked_occurrences"))

    def test_unresolved_attendance_blocks_forecast_but_trusted_counts_remain(self):
        with self._open() as con:
            log_attendance(con, "Mathematics", "attended", occurred_on=self.today)
            record = log_attendance(con, "Mathematics", "skipped", occurred_on=self.today, session_number=2)
            con.execute("UPDATE attendance SET session_number=NULL WHERE id=?", (record,))
            generate_timetable(con, self.semester_id)
            result = build_forecast(con, self.semester_id, today=self.today, subject_id=self.subject_id)
            self.assertFalse(result.definitive)
            self.assertEqual(result.attended, 1)
            self.assertEqual(result.completed, 1)
            self.assertTrue(result.review_ids.get("unresolved_attendance"))

    def test_deleting_linked_attendance_leaves_occurrence_for_explicit_review(self):
        with self._open() as con:
            rule_id, _ = add_rule(con, "Mathematics", weekday=self.today.isoweekday(), starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            occurrence = con.execute(
                "SELECT id FROM scheduled_sessions WHERE rule_id=? AND scheduled_on=?",
                (rule_id, self.today.isoformat()),
            ).fetchone()
            record_id = log_attendance(con, "Mathematics", "attended", scheduled_session_id=int(occurrence[0]))
            delete_attendance(con, record_id)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attendance WHERE id=?", (record_id,)).fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT status FROM scheduled_sessions WHERE id=?", (occurrence[0],)).fetchone()[0], "scheduled")
            forecast = build_forecast(con, self.semester_id, today=self.today)
            self.assertFalse(forecast.definitive)
            self.assertIn(int(occurrence[0]), forecast.review_ids.get("pending_today_occurrences", []))

    def test_unknown_semester_snapshot_is_flagged_not_assigned_automatically(self):
        with self._open() as con:
            record = log_attendance(con, "Mathematics", "attended", occurred_on=self.today)
            con.execute("UPDATE attendance SET semester_id=NULL WHERE id=?", (record,))
            generate_timetable(con, self.semester_id)
            result = build_forecast(con, self.semester_id, today=self.today, subject_id=self.subject_id)
            self.assertFalse(result.definitive)
            self.assertTrue(result.review_ids.get("unknown_semester"))
            self.assertIsNone(con.execute("SELECT semester_id FROM attendance WHERE id=?", (record,)).fetchone()[0])

    def test_invalid_link_is_reported_and_category_review_is_scoped(self):
        with self._open() as con:
            # A class attendance row is deliberately made inconsistent with its schedule link.
            rule, _ = add_rule(con, "Mathematics", weekday=self.today.isoweekday(), starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            occurrence = con.execute("SELECT * FROM scheduled_sessions WHERE rule_id=? AND scheduled_on=?", (rule, self.today.isoformat())).fetchone()
            record = log_attendance(con, "Mathematics", "attended", scheduled_session_id=int(occurrence["id"]))
            con.execute("UPDATE attendance SET kind='lab' WHERE id=?", (record,))
            class_result = build_forecast(con, self.semester_id, today=self.today, subject_id=self.subject_id, kind="class")
            self.assertFalse(class_result.definitive)
            self.assertTrue(class_result.review_ids.get("inconsistent_attendance_links"))



class MigrationAndRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def create_v3_database(self, path: Path) -> tuple[int, int]:
        con = _connect(path)
        con.execute("BEGIN")
        con.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        from pulsecli.database import MIGRATION_NAMES
        for version, migration in enumerate((_migration_1, _migration_2, _migration_3), 1):
            migration(con)
            con.execute("INSERT INTO schema_migrations(version,name) VALUES (?,?)", (version, MIGRATION_NAMES[version]))
            con.execute(f"PRAGMA user_version={version}")
        con.execute("INSERT INTO semesters(name,starts_on,ends_on) VALUES ('Legacy Semester','2026-11-23','2026-11-29')")
        semester_id = int(con.execute("SELECT id FROM semesters WHERE name='Legacy Semester'").fetchone()[0])
        con.execute("INSERT INTO subjects(name,name_key,semester_id) VALUES ('Legacy Maths','legacy maths',?)", (semester_id,))
        subject_id = int(con.execute("SELECT id FROM subjects WHERE name='Legacy Maths'").fetchone()[0])
        con.execute("INSERT INTO attendance(id,subject_id,kind,status,occurred_on,note,semester_id,session_number) VALUES (41,?,'class','attended','2026-11-24','preserve me',?,7)", (subject_id, semester_id))
        con.commit()
        con.close()
        return semester_id, subject_id

    def test_v3_to_v4_migration_preserves_history_and_adds_null_links(self):
        path = self.root / "release-v3.db"
        semester_id, subject_id = self.create_v3_database(path)
        with get_connection(path) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual([int(row["version"]) for row in schema_status(con)], [1, 2, 3, 4, 5])
            row = con.execute("SELECT id,subject_id,kind,status,occurred_on,note,semester_id,session_number,scheduled_session_id FROM attendance WHERE id=41").fetchone()
            self.assertEqual(tuple(row), (41, subject_id, "class", "attended", "2026-11-24", "preserve me", semester_id, 7, None))
            self.assertEqual(con.execute("SELECT COUNT(*) FROM timetable_rules").fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM timetable_holidays").fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM scheduled_sessions").fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM timetable_generation").fetchone()[0], 0)

    def test_backup_restore_round_trip_preserves_v4_timetable_and_links(self):
        source = self.root / "source.db"
        backup = self.root / "source-backup.db"
        destination = self.root / "restored.db"
        with get_connection(source) as con:
            sid = add_semester(con, "Round Trip", date.today() - timedelta(days=2), date.today() + timedelta(days=2))
            add_subject(con, "Round Trip Subject", semester_name="Round Trip")
            rule, _ = add_rule(con, "Round Trip Subject", weekday=date.today().isoweekday(), starts_at="08:00", ends_at="09:00")
            generate_timetable(con, sid)
            occurrence = con.execute("SELECT id FROM scheduled_sessions WHERE rule_id=? AND scheduled_on=?", (rule, date.today().isoformat())).fetchone()
            record_id = log_attendance(con, "Round Trip Subject", "attended", scheduled_session_id=int(occurrence[0]))
        backup_database(source, backup)
        restore_database(backup, destination, keep_current=False)
        with get_connection(destination) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(con.execute("SELECT scheduled_session_id FROM attendance WHERE id=?", (record_id,)).fetchone()[0], occurrence[0])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM timetable_rules").fetchone()[0], 1)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM scheduled_sessions").fetchone()[0], 1)

    def test_v3_restore_is_staged_through_v4_without_mutating_original_backup(self):
        old_backup = self.root / "old-v3.db"
        destination = self.root / "restore-target.db"
        self.create_v3_database(old_backup)
        original_bytes = old_backup.read_bytes()
        restore_database(old_backup, destination, keep_current=False)
        self.assertEqual(old_backup.read_bytes(), original_bytes)
        with get_connection(destination) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertIsNone(con.execute("SELECT scheduled_session_id FROM attendance WHERE id=41").fetchone()[0])

    def test_v3_migration_failure_is_atomic_and_preserves_pre_migration_backup(self):
        path = self.root / "migration-failure-v3.db"
        self.create_v3_database(path)
        with patch("pulsecli.database._migration_4", side_effect=RuntimeError("injected migration failure")):
            with self.assertRaises(PulseDatabaseError):
                with get_connection(path):
                    pass
        raw = sqlite3.connect(path)
        try:
            self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 3)
            tables = {row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("timetable_rules", tables)
            self.assertEqual(raw.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], 3)
        finally:
            raw.close()
        self.assertTrue(list(self.root.glob("migration-failure-v3.pre-migration-v3-*.db")))

    def test_inconsistent_attendance_link_blocks_backup_and_restore_replacement(self):
        source = self.root / "linked-source.db"
        backup = self.root / "linked-backup.db"
        rejected_backup = self.root / "should-not-exist.db"
        active = self.root / "active-target.db"
        with get_connection(source) as con:
            semester_id = add_semester(con, "Link Validation", date.today(), date.today() + timedelta(days=7))
            add_subject(con, "Linked Subject", semester_name="Link Validation")
            add_subject(con, "Other Subject", semester_name="Link Validation")
            first = add_additional_session(con, "Linked Subject", scheduled_on=date.today(), starts_at="09:00", ends_at="10:00")
            second = add_additional_session(con, "Other Subject", scheduled_on=date.today() + timedelta(days=1), starts_at="09:00", ends_at="10:00")
            record_id = log_attendance(con, "Linked Subject", "attended", scheduled_session_id=first)
        backup_database(source, backup)
        with closing(sqlite3.connect(source)) as raw, raw:
            raw.execute("UPDATE attendance SET scheduled_session_id=? WHERE id=?", (second, record_id))
        with self.assertRaises(PulseDatabaseError):
            backup_database(source, rejected_backup)
        self.assertFalse(rejected_backup.exists())
        with closing(sqlite3.connect(backup)) as raw, raw:
            raw.execute("UPDATE attendance SET scheduled_session_id=? WHERE id=?", (second, record_id))
        with get_connection(active) as con:
            add_subject(con, "Keep Active")
        before = active.read_bytes()
        with self.assertRaises(PulseDatabaseError):
            restore_database(backup, active)
        self.assertEqual(active.read_bytes(), before)

    def test_corrupt_scheduled_occurrence_blocks_backup_without_mutating_source(self):
        source = self.root / "invalid-v4.db"
        backup = self.root / "invalid-backup.db"
        with get_connection(source) as con:
            sid = add_semester(con, "Corrupt", date.today(), date.today() + timedelta(days=7))
            add_subject(con, "Corrupt Subject", semester_name="Corrupt")
            occurrence = add_additional_session(con, "Corrupt Subject", scheduled_on=date.today() + timedelta(days=1), starts_at="09:00", ends_at="10:00")
            con.execute("UPDATE scheduled_sessions SET scheduled_on='2024-02-30' WHERE id=?", (occurrence,))
        before = source.read_bytes()
        with self.assertRaises(PulseDatabaseError):
            backup_database(source, backup)
        self.assertEqual(source.read_bytes(), before)
        self.assertFalse(backup.exists())

class M02HardeningTests(M02Case):
    def test_disable_then_enable_rule_invalidates_and_rebuilds_coverage(self):
        with self._open() as con:
            rule_id, _ = add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00")
            disable_rule(con, rule_id)
            generate_timetable(con, self.semester_id)
            self.assertTrue(get_generation_status(con, self.semester_id)[0])
            from pulsecli.timetable import enable_rule
            enable_rule(con, rule_id)
            self.assertFalse(get_generation_status(con, self.semester_id)[0])
            result = generate_timetable(con, self.semester_id)
            self.assertGreater(result["inserted"], 0)
            self.assertTrue(get_generation_status(con, self.semester_id)[0])

    def test_concurrent_generation_is_serialized_and_idempotent(self):
        with self._open() as con:
            add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00")
        def worker():
            with get_connection(self.db) as con:
                return generate_timetable(con, self.semester_id)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: worker(), range(4)))
        with self._open() as con:
            count = int(con.execute("SELECT COUNT(*) FROM scheduled_sessions WHERE semester_id=?", (self.semester_id,)).fetchone()[0])
            self.assertEqual(count, 1)
            self.assertEqual(sum(int(result["inserted"]) for result in results), 1)

    def test_missing_expected_recurrence_invalidates_coverage(self):
        with self._open() as con:
            rule_id, _ = add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            occurrence = con.execute("SELECT id FROM scheduled_sessions WHERE rule_id=? LIMIT 1", (rule_id,)).fetchone()
            con.execute("DELETE FROM scheduled_sessions WHERE id=?", (occurrence[0],))
            ok, reason = get_generation_status(con, self.semester_id)
            self.assertFalse(ok)
            self.assertIn("missing the occurrence", reason)

    def test_reserved_reschedule_cancellation_reason_is_rejected(self):
        with self._open() as con:
            add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            occurrence = con.execute("SELECT id FROM scheduled_sessions WHERE status='scheduled' LIMIT 1").fetchone()
            with self.assertRaisesRegex(ValueError, "reserved"):
                cancel_session(con, int(occurrence[0]), "rescheduled")

    def test_subject_semester_reassignment_is_frozen_after_timetable_creation(self):
        with self._open() as con:
            add_semester(con, "Other Semester", self.week_start + timedelta(days=1), self.week_end + timedelta(days=1))
            add_rule(con, "Mathematics", weekday=1, starts_at="09:00", ends_at="10:00")
            with self.assertRaisesRegex(ValueError, "semester assignment is frozen"):
                update_subject(con, "Mathematics", semester_name="Other Semester")

    def test_linking_future_legacy_attendance_is_rejected(self):
        with self._open() as con:
            self._extend_semester_through(con, self.today + timedelta(days=1))
            occurrence = add_additional_session(
                con, "Mathematics", scheduled_on=self.today + timedelta(days=1),
                starts_at="09:00", ends_at="10:00",
            )
            cursor = con.execute(
                "INSERT INTO attendance(subject_id,semester_id,kind,status,occurred_on,note,session_number) VALUES (?,?,?,?,?,?,?)",
                (self.subject_id, self.semester_id, "class", "attended", (self.today + timedelta(days=1)).isoformat(), "future legacy", 8),
            )
            with self.assertRaisesRegex(ValueError, "non-future completed"):
                link_attendance_to_scheduled_session(con, int(cursor.lastrowid), occurrence)


class M02CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "cli.db"
        from typer.testing import CliRunner
        from pulsecli.cli import app
        self.runner = CliRunner()
        self.app = app

    def tearDown(self):
        self.tmp.cleanup()

    def invoke(self, *args):
        return self.runner.invoke(self.app, ["--db", str(self.db), *args])

    def test_cli_rule_generate_attendance_and_forecast_workflow(self):
        from datetime import date, timedelta
        start = date.today()
        end = start + timedelta(days=6)
        result = self.invoke("semester", "add", "M02 CLI", "--start-date", start.isoformat(), "--end-date", end.isoformat(), "--current")
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke("subject", "add", "CS", "--semester", "M02 CLI")
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke("timetable", "rule", "add", "CS", "--weekday", str(start.isoweekday()), "--start", "09:00", "--end", "10:00")
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke("timetable", "generate", "--semester", "M02 CLI")
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke("timetable", "week", "--date", start.isoformat())
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("SCHEDULED", result.stdout)
        with get_connection(self.db) as con:
            occurrence = con.execute("SELECT id FROM scheduled_sessions WHERE scheduled_on=?", (start.isoformat(),)).fetchone()
        result = self.invoke("attendance", "log", "CS", "attended", "--scheduled-session", str(occurrence[0]))
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke("forecast", "--semester", "M02 CLI", "--target", "85")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("planning assumptions", result.stdout)
        result = self.invoke("forecast", "scenario", "CS", "--semester", "M02 CLI", "--attend", "0", "--skip", "0")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("hypothetical", result.stdout.casefold())

    def test_cli_forecast_subcommand_help_is_registered(self):
        result = self.invoke("forecast", "--help")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("scenario", result.stdout)
        result = self.invoke("timetable", "rule", "--help")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("enable", result.stdout)


class M02AtomicityTests(M02Case):
    def test_generation_failure_rolls_back_all_occurrences_and_retry_succeeds(self):
        with self._open() as con:
            add_rule(con, "Mathematics", weekday=self.week_start.isoweekday(), starts_at="08:00", ends_at="09:00")
            add_rule(con, "Mathematics", weekday=(self.week_start + timedelta(days=1)).isoweekday(), starts_at="09:00", ends_at="10:00", kind="lab")
            failing_date = (self.week_start + timedelta(days=1)).isoformat()
            con.execute(f"""CREATE TRIGGER injected_generation_failure BEFORE INSERT ON scheduled_sessions
                WHEN NEW.scheduled_on='{failing_date}' BEGIN SELECT RAISE(ABORT,'injected generation failure'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                generate_timetable(con, self.semester_id)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM scheduled_sessions").fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM timetable_generation").fetchone()[0], 0)
            con.execute("DROP TRIGGER injected_generation_failure")
            result = generate_timetable(con, self.semester_id)
            self.assertEqual(result["inserted"], 2)

    def test_reschedule_insert_failure_restores_original_occurrence(self):
        with self._open() as con:
            rule, _ = add_rule(con, "Mathematics", weekday=self.week_start.isoweekday(), starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            original = con.execute("SELECT id FROM scheduled_sessions WHERE rule_id=? ORDER BY id LIMIT 1", (rule,)).fetchone()
            con.execute("CREATE TRIGGER injected_reschedule_failure BEFORE INSERT ON scheduled_sessions WHEN NEW.origin='rescheduled' BEGIN SELECT RAISE(ABORT,'injected reschedule failure'); END")
            replacement_date = self.week_start + timedelta(days=1)
            with self.assertRaises(sqlite3.IntegrityError):
                reschedule_session(con, int(original[0]), scheduled_on=replacement_date, starts_at="11:00", ends_at="12:00")
            self.assertEqual(con.execute("SELECT status FROM scheduled_sessions WHERE id=?", (original[0],)).fetchone()[0], "scheduled")
            self.assertEqual(con.execute("SELECT COUNT(*) FROM scheduled_sessions WHERE replaces_session_id=?", (original[0],)).fetchone()[0], 0)
            con.execute("DROP TRIGGER injected_reschedule_failure")
            replacement = reschedule_session(con, int(original[0]), scheduled_on=replacement_date, starts_at="11:00", ends_at="12:00")
            self.assertGreater(replacement, 0)

    def test_completed_linked_occurrence_cannot_be_cancelled_or_rescheduled(self):
        with self._open() as con:
            rule, _ = add_rule(con, "Mathematics", weekday=self.today.isoweekday(), starts_at="09:00", ends_at="10:00")
            generate_timetable(con, self.semester_id)
            session = con.execute("SELECT id FROM scheduled_sessions WHERE rule_id=? AND scheduled_on=?", (rule, self.today.isoformat())).fetchone()
            log_attendance(con, "Mathematics", "attended", scheduled_session_id=int(session[0]))
            with self.assertRaisesRegex(ValueError, "completed attendance linked"):
                cancel_session(con, int(session[0]), "Cancelled")
            with self.assertRaisesRegex(ValueError, "completed attendance linked"):
                reschedule_session(con, int(session[0]), scheduled_on=self.today + timedelta(days=1), starts_at="11:00", ends_at="12:00")
