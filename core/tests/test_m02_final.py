"""PULSE-M02 final attendance-trust release-gate regressions (P-037/P-038)."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from io import StringIO
from pathlib import Path

from rich.console import Console

from pulsecli.academics import add_semester
from pulsecli.attendance import (
    add_subject,
    attendance_data_quality,
    attendance_requires_review,
    delete_attendance,
    edit_attendance,
    log_attendance,
    reconcile_attendance_session,
    summarize_attendance,
)
from pulsecli.dashboard import build_weekly_stats, classify_attendance, render_dashboard
from pulsecli.database import (
    MIGRATION_NAMES,
    _connect,
    _migration_1,
    _migration_2,
    _migration_3,
    _migration_4,
    backup_database,
    get_connection,
    restore_database,
)
from pulsecli.forecast import build_forecast
from pulsecli.timetable import add_rule, cancel_session
from pulsecli.timetable_validation import rules_fingerprint


class AttendanceTrustReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.today = date.today()

    def tearDown(self):
        self.temp.cleanup()

    def make_v4_duplicate_database(self, path: Path, *, duplicate_count: int = 2, linked: bool = True):
        """Build a genuine v4 layout with duplicate physical sessions and optional links."""
        occurrence_day = self.today - timedelta(days=1)
        semester_start = occurrence_day - timedelta(days=3)
        semester_end = self.today + timedelta(days=10)
        raw = _connect(path)
        try:
            raw.execute("BEGIN")
            raw.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            for version, migration in enumerate((_migration_1, _migration_2, _migration_3, _migration_4), 1):
                migration(raw)
                raw.execute("INSERT INTO schema_migrations(version,name) VALUES (?,?)", (version, MIGRATION_NAMES[version]))
                raw.execute(f"PRAGMA user_version={version}")

            semester_id = add_semester(raw, "Final Gate Semester", semester_start, semester_end)
            subject_id = add_subject(raw, "Final Gate Mathematics", semester_name="Final Gate Semester")
            rule_id, _ = add_rule(
                raw, "Final Gate Mathematics", weekday=occurrence_day.isoweekday(),
                starts_at="09:00", ends_at="10:00", active_from=occurrence_day,
                active_through=occurrence_day,
            )
            occurrence_ids = []
            for index in range(duplicate_count):
                if index == 0:
                    cursor = raw.execute(
                        """INSERT INTO scheduled_sessions
                           (rule_id,recurrence_date,semester_id,subject_id,kind,scheduled_on,
                            starts_at,ends_at,origin,status)
                           VALUES (?,?,?,?,'class',?,'09:00','10:00','recurring','scheduled')""",
                        (rule_id, occurrence_day.isoformat(), semester_id, subject_id, occurrence_day.isoformat()),
                    )
                else:
                    cursor = raw.execute(
                        """INSERT INTO scheduled_sessions
                           (semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,origin,status)
                           VALUES (?,?,'class',?,'09:00','10:00','additional','scheduled')""",
                        (semester_id, subject_id, occurrence_day.isoformat()),
                    )
                occurrence_ids.append(int(cursor.lastrowid))

            attendance_ids = []
            if linked:
                for number, occurrence_id in enumerate(occurrence_ids, start=1):
                    cursor = raw.execute(
                        """INSERT INTO attendance
                           (subject_id,semester_id,kind,status,occurred_on,note,session_number,scheduled_session_id)
                           VALUES (?,?,'class','attended',?,'preserved legacy note',?,?)""",
                        (subject_id, semester_id, occurrence_day.isoformat(), number, occurrence_id),
                    )
                    attendance_ids.append(int(cursor.lastrowid))
            else:
                # v4 history may contain an independent manual row with no
                # schedule-link provenance. Migration must not infer one.
                cursor = raw.execute(
                    """INSERT INTO attendance
                       (subject_id,semester_id,kind,status,occurred_on,note,session_number,scheduled_session_id)
                       VALUES (?,?,'class','attended',?,'pre-existing unlinked manual row',1,NULL)""",
                    (subject_id, semester_id, occurrence_day.isoformat()),
                )
                attendance_ids.append(int(cursor.lastrowid))
            raw.execute(
                """INSERT INTO timetable_generation
                   (semester_id,covered_from,covered_through,rules_fingerprint,generated_at)
                   VALUES (?,?,?,?,CURRENT_TIMESTAMP)""",
                (semester_id, semester_start.isoformat(), semester_end.isoformat(), rules_fingerprint(raw, semester_id)),
            )
            raw.commit()
            return semester_id, subject_id, occurrence_ids, attendance_ids, occurrence_day
        finally:
            raw.close()

    def open_v5(self, path: Path):
        return get_connection(path)

    def forecast(self, connection, semester_id, subject_id, *, kind=None):
        return build_forecast(connection, semester_id, subject_id=subject_id, kind=kind, today=self.today)

    def test_unlink_quarantined_link_stays_unresolved_after_cancellation_until_erroneous_row_deleted(self):
        path = self.root / "p037-unlink-retains-unresolved.db"
        semester_id, subject_id, occurrences, attendance, day = self.make_v4_duplicate_database(path)
        with self.open_v5(path) as con:
            initial = self.forecast(con, semester_id, subject_id)
            self.assertEqual((initial.attended, initial.completed), (0, 0))
            self.assertFalse(initial.definitive)

            before = con.execute(
                "SELECT id,status,occurred_on,semester_id,note,session_number,scheduled_session_id "
                "FROM attendance WHERE id=?", (attendance[1],),
            ).fetchone()
            edit_attendance(con, attendance[1], unlink_scheduled_session=True)
            after = con.execute(
                "SELECT id,status,occurred_on,semester_id,note,session_number,scheduled_session_id "
                "FROM attendance WHERE id=?", (attendance[1],),
            ).fetchone()
            self.assertEqual(tuple(after[:5]), tuple(before[:5]))
            self.assertIsNone(after[5])
            self.assertIsNone(after[6])

            cancel_session(con, occurrences[1], "Duplicate physical session")
            still_review = self.forecast(con, semester_id, subject_id)
            self.assertEqual((still_review.attended, still_review.completed), (1, 1))
            self.assertFalse(still_review.definitive)
            self.assertIn(attendance[1], still_review.review_ids["unresolved_attendance"])
            summary = summarize_attendance(con, subject_id, "class")
            self.assertEqual((summary.total, summary.attended, summary.unresolved_records), (1, 1, 1))
            self.assertTrue(attendance_requires_review(summary=summary))

            # The user explicitly identifies this second record as erroneous.
            delete_attendance(con, attendance[1])
            final = self.forecast(con, semester_id, subject_id)
            final_summary = summarize_attendance(con, subject_id, "class")
            self.assertTrue(final.definitive, final.review_reasons)
            self.assertEqual((final.attended, final.completed), (1, 1))
            self.assertEqual((final_summary.total, final_summary.attended), (1, 1))
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attendance WHERE id=?", (attendance[0],)).fetchone()[0], 1)

    def test_explicit_reconciliation_can_make_unlinked_history_a_valid_independent_manual_record(self):
        path = self.root / "p037-explicit-identity.db"
        semester_id, subject_id, occurrences, attendance, _ = self.make_v4_duplicate_database(path)
        with self.open_v5(path) as con:
            edit_attendance(con, attendance[1], unlink_scheduled_session=True)
            cancel_session(con, occurrences[1], "Duplicate physical session")
            unresolved = summarize_attendance(con, subject_id, "class")
            self.assertEqual(unresolved.total, 1)
            self.assertEqual(unresolved.unresolved_records, 1)
            self.assertFalse(self.forecast(con, semester_id, subject_id).definitive)

            # Session number 2 is assigned only after the user makes this explicit choice.
            reconcile_attendance_session(con, attendance[1], 2)
            result = self.forecast(con, semester_id, subject_id)
            summary = summarize_attendance(con, subject_id, "class")
            self.assertTrue(result.definitive, result.review_reasons)
            self.assertEqual((result.attended, result.completed), (2, 2))
            self.assertEqual((summary.total, summary.attended, summary.unresolved_records), (2, 2, 0))

    def test_failed_session_reconciliation_is_atomic_and_preserves_other_rows(self):
        path = self.root / "p037-reconcile-rollback.db"
        _, subject_id, occurrences, attendance, _ = self.make_v4_duplicate_database(path)
        with self.open_v5(path) as con:
            edit_attendance(con, attendance[1], unlink_scheduled_session=True)
            before_first = tuple(con.execute("SELECT * FROM attendance WHERE id=?", (attendance[0],)).fetchone())
            before_second = tuple(con.execute("SELECT * FROM attendance WHERE id=?", (attendance[1],)).fetchone())
            with self.assertRaisesRegex(ValueError, "already assigned"):
                reconcile_attendance_session(con, attendance[1], 1)
            self.assertEqual(tuple(con.execute("SELECT * FROM attendance WHERE id=?", (attendance[0],)).fetchone()), before_first)
            self.assertEqual(tuple(con.execute("SELECT * FROM attendance WHERE id=?", (attendance[1],)).fetchone()), before_second)

    def test_ordinary_unlink_of_unambiguous_occurrence_keeps_existing_session_identity(self):
        path = self.root / "p037-normal-unlink.db"
        semester_id, subject_id, occurrences, attendance, _ = self.make_v4_duplicate_database(
            path, duplicate_count=1,
        )
        with self.open_v5(path) as con:
            self.assertEqual(con.execute("SELECT identity_conflict FROM scheduled_sessions WHERE id=?", (occurrences[0],)).fetchone()[0], 0)
            edit_attendance(con, attendance[0], unlink_scheduled_session=True)
            row = con.execute("SELECT session_number,scheduled_session_id FROM attendance WHERE id=?", (attendance[0],)).fetchone()
            self.assertEqual(row[0], 1)
            self.assertIsNone(row[1])
            summary = summarize_attendance(con, subject_id, "class")
            self.assertEqual((summary.total, summary.attended, summary.unresolved_records), (1, 1, 0))
            self.assertEqual(summary.ambiguous_linked_records, 0)
            self.assertEqual(summary.inconsistent_linked_records, 0)

    def test_summary_forecast_and_quality_agree_on_quarantined_links(self):
        path = self.root / "p038-summary-agreement.db"
        semester_id, subject_id, occurrences, attendance, day = self.make_v4_duplicate_database(path)
        with self.open_v5(path) as con:
            # Independent manual lab attendance remains trustworthy and scoped separately.
            manual_id = log_attendance(
                con, "Final Gate Mathematics", "attended", kind="lab", occurred_on=day,
                session_number=1,
            )
            forecast = self.forecast(con, semester_id, subject_id, kind="class")
            summary = summarize_attendance(con, subject_id)
            class_summary = summarize_attendance(con, subject_id, "class")
            lab_summary = summarize_attendance(con, subject_id, "lab")
            lab_forecast = self.forecast(con, semester_id, subject_id, kind="lab")
            quality = attendance_data_quality(con)

            self.assertEqual((forecast.attended, forecast.completed), (0, 0))
            self.assertFalse(forecast.definitive)
            self.assertEqual((class_summary.total, class_summary.attended), (0, 0))
            self.assertEqual(class_summary.ambiguous_linked_records, 2)
            self.assertEqual((lab_summary.total, lab_summary.attended), (1, 1))
            self.assertTrue(lab_forecast.definitive, lab_forecast.review_reasons)
            self.assertEqual((lab_forecast.attended, lab_forecast.completed), (1, 1))
            self.assertEqual(classify_attendance(class_summary)[0], "DATA REVIEW")
            self.assertEqual(classify_attendance(lab_summary)[0], "ON TRACK")
            self.assertEqual((summary.total, summary.attended), (1, 1))
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attendance WHERE id=?", (manual_id,)).fetchone()[0], 1)
            self.assertEqual(set(quality["ambiguous_linked_attendance_ids"]), set(attendance))
            self.assertEqual(set(quality["ambiguous_linked_occurrence_ids"]), set(occurrences))
            self.assertTrue(attendance_requires_review(quality=quality))
            self.assertTrue(attendance_requires_review(summary=class_summary))
            self.assertFalse(attendance_requires_review(summary=lab_summary))

    def test_dashboard_shows_review_without_aggregate_all_clear(self):
        path = self.root / "p038-dashboard.db"
        semester_id, subject_id, occurrences, attendance, _ = self.make_v4_duplicate_database(path)
        with self.open_v5(path) as con:
            log_attendance(
                con, "Final Gate Mathematics", "attended", kind="lab", occurred_on=self.today - timedelta(days=1),
                session_number=1,
            )
            stats = build_weekly_stats(con, today=self.today)
            subject_row = stats.attendance[0]
            self.assertEqual(classify_attendance(subject_row["class"])[0], "DATA REVIEW")
            self.assertEqual(classify_attendance(subject_row["lab"])[0], "ON TRACK")
            self.assertEqual(classify_attendance(subject_row["overall"])[0], "DATA REVIEW")
            output = StringIO()
            render_dashboard(Console(file=output, width=140), stats)
            rendered = output.getvalue()
            self.assertIn("DATA REVIEW", rendered)
            self.assertIn(f"#{attendance[0]}", rendered)
            self.assertIn(f"#{occurrences[0]}", rendered)
            self.assertNotIn("None — all resolved records meet", rendered)

    def test_unresolved_identity_survives_backup_restore_and_summary_forecast_agree(self):
        path = self.root / "p037-backup-source.db"
        backup = self.root / "p037-backup.db"
        restored = self.root / "p037-restored.db"
        semester_id, subject_id, occurrences, attendance, _ = self.make_v4_duplicate_database(path)
        with self.open_v5(path) as con:
            edit_attendance(con, attendance[1], unlink_scheduled_session=True)
            cancel_session(con, occurrences[1], "Duplicate physical session")
            self.assertEqual(summarize_attendance(con, subject_id, "class").unresolved_records, 1)
            self.assertFalse(self.forecast(con, semester_id, subject_id).definitive)
        backup_database(path, backup)
        restore_database(backup, restored, keep_current=False)
        with self.open_v5(restored) as con:
            row = con.execute("SELECT session_number,scheduled_session_id FROM attendance WHERE id=?", (attendance[1],)).fetchone()
            self.assertEqual(tuple(row), (None, None))
            summary = summarize_attendance(con, subject_id, "class")
            result = self.forecast(con, semester_id, subject_id)
            self.assertEqual(summary.unresolved_records, 1)
            self.assertEqual((summary.total, result.attended, result.completed), (1, 1, 1))
            self.assertFalse(result.definitive)

    def test_unlinked_legacy_rows_without_provenance_are_not_reclassified(self):
        path = self.root / "p037-old-unlinked.db"
        semester_id, subject_id, occurrences, attendance, day = self.make_v4_duplicate_database(path, linked=False)
        with self.open_v5(path) as con:
            # This row was already manual/unlinked in the v4 file. There is no
            # persisted provenance proving it was formerly linked elsewhere.
            summary = summarize_attendance(con, subject_id, "class")
            self.assertEqual((summary.total, summary.attended), (1, 1))
            self.assertEqual(summary.unresolved_records, 0)
            self.assertEqual(con.execute("SELECT scheduled_session_id FROM attendance WHERE id=?", (attendance[0],)).fetchone()[0], None)


if __name__ == "__main__":
    unittest.main()
