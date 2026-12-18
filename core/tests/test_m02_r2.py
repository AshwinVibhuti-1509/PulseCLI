"""PULSE-M02-R2 regressions for P-035 and P-036 quarantine integrity."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path
import unittest

from test_m02_r1 import M02R1Case

from pulsecli.academics import add_semester
from pulsecli.attendance import (
    delete_attendance,
    edit_attendance,
    link_attendance_to_scheduled_session,
    log_attendance,
    add_subject,
    reconcile_attendance_session,
)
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
from pulsecli.timetable import (
    add_additional_session,
    add_holiday,
    cancel_session,
    generate_timetable,
    reschedule_session,
)
from pulsecli.timetable_validation import rules_fingerprint


class QuarantineLifecycleTests(M02R1Case):
    """Exercise an authentic v4 layout so the v5 migration performs quarantine."""

    def make_legacy_v4(
        self,
        path: Path,
        *,
        day=None,
        duplicate_count: int = 2,
        linked_attendance: bool = False,
        manual_attendance: bool = False,
    ) -> tuple[int, int, list[int], list[int], int | None]:
        scheduled_day = day or (self.today + timedelta(days=1))
        semester_end = max(self.today + timedelta(days=7), scheduled_day + timedelta(days=7))
        raw = _connect(path)
        try:
            raw.execute("BEGIN")
            raw.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            for version, migration in enumerate((_migration_1, _migration_2, _migration_3, _migration_4), 1):
                migration(raw)
                raw.execute("INSERT INTO schema_migrations(version,name) VALUES (?,?)", (version, MIGRATION_NAMES[version]))
                raw.execute(f"PRAGMA user_version={version}")

            semester_id = add_semester(raw, "R2 Semester", scheduled_day, semester_end)
            subject_id = add_subject(raw, "R2 Mathematics", semester_name="R2 Semester")
            rule_id, _ = __import__("pulsecli.timetable", fromlist=["add_rule"]).add_rule(
                raw, "R2 Mathematics", weekday=scheduled_day.isoweekday(),
                starts_at="09:00", ends_at="10:00", active_from=scheduled_day,
                active_through=scheduled_day,
            )
            occurrence_ids: list[int] = []
            for index in range(duplicate_count):
                if index == 0:
                    cursor = raw.execute(
                        """INSERT INTO scheduled_sessions
                           (rule_id,recurrence_date,semester_id,subject_id,kind,scheduled_on,
                            starts_at,ends_at,origin,status)
                           VALUES (?,?,?,?,'class',?,'09:00','10:00','recurring','scheduled')""",
                        (rule_id, scheduled_day.isoformat(), semester_id, subject_id, scheduled_day.isoformat()),
                    )
                else:
                    cursor = raw.execute(
                        """INSERT INTO scheduled_sessions
                           (semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,origin,status)
                           VALUES (?,?,'class',?,'09:00','10:00','additional','scheduled')""",
                        (semester_id, subject_id, scheduled_day.isoformat()),
                    )
                occurrence_ids.append(int(cursor.lastrowid))

            attendance_ids: list[int] = []
            if linked_attendance:
                for index, occurrence_id in enumerate(occurrence_ids, start=1):
                    cursor = raw.execute(
                        """INSERT INTO attendance
                           (subject_id,semester_id,kind,status,occurred_on,note,session_number,scheduled_session_id)
                           VALUES (?,?,'class','attended',?,'legacy linked row',?,?)""",
                        (subject_id, semester_id, scheduled_day.isoformat(), index, occurrence_id),
                    )
                    attendance_ids.append(int(cursor.lastrowid))

            manual_id = None
            if manual_attendance:
                cursor = raw.execute(
                    """INSERT INTO attendance
                       (subject_id,semester_id,kind,status,occurred_on,note,session_number,scheduled_session_id)
                       VALUES (?,?,'class','attended',?,'legacy manual row',?,NULL)""",
                    (subject_id, semester_id, scheduled_day.isoformat(), duplicate_count + 1),
                )
                manual_id = int(cursor.lastrowid)

            # Install v4-era coverage metadata that exactly represents this
            # single recurring date; migration 5 will add its JSON snapshot.
            raw.execute(
                """INSERT INTO timetable_generation
                   (semester_id,covered_from,covered_through,rules_fingerprint,generated_at)
                   VALUES (?,?,?,?,CURRENT_TIMESTAMP)""",
                (semester_id, scheduled_day.isoformat(), semester_end.isoformat(), rules_fingerprint(raw, semester_id)),
            )
            raw.commit()
            return semester_id, subject_id, occurrence_ids, attendance_ids, manual_id
        finally:
            raw.close()

    def _upgrade(self, path: Path):
        return get_connection(path)

    def _forecast(self, con, semester_id: int, subject_id: int, **kwargs):
        return build_forecast(con, semester_id, subject_id=subject_id, today=self.today, **kwargs)

    def test_cancel_one_legacy_duplicate_makes_forecast_definitive(self):
        path = self.root / "p035-cancel-one.db"
        sid, subject, ids, _, _ = self.make_legacy_v4(path)
        with self._upgrade(path) as con:
            cancel_session(con, ids[0], "User reconciled duplicate candidate")
            cancelled = con.execute("SELECT status,identity_conflict FROM scheduled_sessions WHERE id=?", (ids[0],)).fetchone()
            survivor = con.execute("SELECT status,identity_conflict FROM scheduled_sessions WHERE id=?", (ids[1],)).fetchone()
            self.assertEqual((cancelled["status"], cancelled["identity_conflict"]), ("cancelled", 1))
            self.assertEqual((survivor["status"], survivor["identity_conflict"]), ("scheduled", 0))
            result = self._forecast(con, sid, subject)
            self.assertTrue(result.definitive, result.review_reasons)
            self.assertEqual(result.remaining, 1)
            self.assertNotIn("duplicate_schedule_identity", result.review_ids)

    def test_cancelling_all_legacy_candidates_removes_forecast_blocker(self):
        path = self.root / "p035-cancel-all.db"
        sid, subject, ids, _, _ = self.make_legacy_v4(path)
        with self._upgrade(path) as con:
            cancel_session(con, ids[0], "Resolve candidate one")
            cancel_session(con, ids[1], "Resolve candidate two")
            result = self._forecast(con, sid, subject)
            self.assertTrue(result.definitive, result.review_reasons)
            self.assertEqual(result.remaining, 0)
            self.assertNotIn("duplicate_schedule_identity", result.review_ids)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM scheduled_sessions WHERE status='cancelled'").fetchone()[0], 2)

    def test_reschedule_resolves_original_duplicate_without_historical_blocker(self):
        path = self.root / "p035-reschedule.db"
        sid, subject, ids, _, _ = self.make_legacy_v4(path)
        with self._upgrade(path) as con:
            replacement = reschedule_session(
                con, ids[0], scheduled_on=self.start + timedelta(days=2),
                starts_at="11:00", ends_at="12:00",
            )
            result = self._forecast(con, sid, subject)
            self.assertTrue(result.definitive, result.review_reasons)
            self.assertNotIn("duplicate_schedule_identity", result.review_ids)
            self.assertEqual(con.execute("SELECT status,identity_conflict FROM scheduled_sessions WHERE id=?", (ids[0],)).fetchone()[0], "cancelled")
            self.assertEqual(con.execute("SELECT identity_conflict FROM scheduled_sessions WHERE id=?", (ids[1],)).fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT replaces_session_id FROM scheduled_sessions WHERE id=?", (replacement,)).fetchone()[0], ids[0])

    def test_holiday_cancelling_duplicate_candidates_does_not_block_forecast(self):
        path = self.root / "p035-holiday.db"
        sid, subject, ids, _, _ = self.make_legacy_v4(path)
        with self._upgrade(path) as con:
            _, affected = add_holiday(con, sid, self.start, "Campus holiday")
            self.assertEqual(set(affected), set(ids))
            result = self._forecast(con, sid, subject)
            self.assertTrue(result.definitive, result.review_reasons)
            self.assertEqual(result.remaining, 0)
            self.assertNotIn("duplicate_schedule_identity", result.review_ids)

    def test_three_candidates_partially_reconciled_remain_blocking(self):
        path = self.root / "p035-three.db"
        sid, subject, ids, _, _ = self.make_legacy_v4(path, duplicate_count=3)
        with self._upgrade(path) as con:
            cancel_session(con, ids[0], "Resolve one candidate")
            result = self._forecast(con, sid, subject)
            self.assertFalse(result.definitive)
            self.assertEqual(set(result.review_ids["duplicate_schedule_identity"]), set(ids[1:]))
            self.assertEqual(result.remaining, 0)

    def test_generation_is_idempotent_after_duplicate_reconciliation(self):
        path = self.root / "p035-regenerate.db"
        sid, subject, ids, _, _ = self.make_legacy_v4(path)
        with self._upgrade(path) as con:
            cancel_session(con, ids[0], "Resolve duplicate")
            before = con.execute("SELECT COUNT(*) FROM scheduled_sessions").fetchone()[0]
            result = generate_timetable(con, sid)
            after = con.execute("SELECT COUNT(*) FROM scheduled_sessions").fetchone()[0]
            self.assertEqual(result["inserted"], 0)
            self.assertEqual(after, before)
            self.assertEqual(con.execute("SELECT status FROM scheduled_sessions WHERE id=?", (ids[0],)).fetchone()[0], "cancelled")
            self.assertTrue(self._forecast(con, sid, subject).definitive)

    def test_reconciled_duplicate_backup_restore_preserves_readiness(self):
        path = self.root / "p035-restore-source.db"
        backup = self.root / "p035-restore-backup.db"
        restored = self.root / "p035-restore-target.db"
        sid, subject, ids, _, _ = self.make_legacy_v4(path)
        with self._upgrade(path) as con:
            cancel_session(con, ids[0], "Resolve duplicate")
            self.assertTrue(self._forecast(con, sid, subject).definitive)
        backup_database(path, backup)
        restore_database(backup, restored, keep_current=False)
        with get_connection(restored) as con:
            result = self._forecast(con, sid, subject)
            self.assertTrue(result.definitive, result.review_reasons)
            rows = con.execute("SELECT id,status,identity_conflict FROM scheduled_sessions ORDER BY id").fetchall()
            self.assertEqual([(r["id"], r["status"], r["identity_conflict"]) for r in rows],
                             [(ids[0], "cancelled", 1), (ids[1], "scheduled", 0)])

    def test_unrelated_subject_forecast_is_not_blocked_by_other_subject_quarantine(self):
        path = self.root / "p035-unrelated-scope.db"
        sid, mathematics, ids, _, _ = self.make_legacy_v4(path)
        with self._upgrade(path) as con:
            physics = add_subject(con, "R2 Physics", semester_name="R2 Semester")
            add_additional_session(con, "R2 Physics", semester_id=sid, scheduled_on=self.start,
                                   starts_at="13:00", ends_at="14:00", kind="lab")
            math_result = self._forecast(con, sid, mathematics)
            physics_result = self._forecast(con, sid, physics, kind="lab")
            self.assertFalse(math_result.definitive)
            self.assertTrue(physics_result.definitive, physics_result.review_reasons)
            self.assertEqual(physics_result.remaining, 1)

    def test_new_attendance_logging_rejects_quarantined_occurrence_without_insert(self):
        path = self.root / "p036-no-new-log.db"
        day = self.today - timedelta(days=1)
        sid, subject, ids, _, _ = self.make_legacy_v4(path, day=day)
        with self._upgrade(path) as con:
            before = con.execute("SELECT COUNT(*) FROM attendance").fetchone()[0]
            with self.assertRaisesRegex(ValueError, "ambiguous duplicate physical identity"):
                log_attendance(con, "R2 Mathematics", "attended", occurred_on=day,
                               session_number=3, scheduled_session_id=ids[0])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], before)

    def test_manual_attendance_link_to_quarantined_occurrence_is_rejected_unchanged(self):
        path = self.root / "p036-no-manual-link.db"
        day = self.today - timedelta(days=1)
        sid, subject, ids, _, manual_id = self.make_legacy_v4(path, day=day, manual_attendance=True)
        with self._upgrade(path) as con:
            before = tuple(con.execute(
                "SELECT id,semester_id,kind,status,occurred_on,session_number,scheduled_session_id FROM attendance WHERE id=?",
                (manual_id,),
            ).fetchone())
            with self.assertRaisesRegex(ValueError, "ambiguous duplicate physical identity"):
                link_attendance_to_scheduled_session(con, manual_id, ids[0])
            after = tuple(con.execute(
                "SELECT id,semester_id,kind,status,occurred_on,session_number,scheduled_session_id FROM attendance WHERE id=?",
                (manual_id,),
            ).fetchone())
            self.assertEqual(after, before)

    def test_legacy_linked_records_migrate_but_are_excluded_from_trusted_counts(self):
        path = self.root / "p036-legacy-links.db"
        backup = self.root / "p036-legacy-links-backup.db"
        restored = self.root / "p036-legacy-links-restored.db"
        day = self.today - timedelta(days=1)
        sid, subject, occurrence_ids, attendance_ids, _ = self.make_legacy_v4(
            path, day=day, linked_attendance=True,
        )
        with self._upgrade(path) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 2)
            self.assertEqual([r[0] for r in con.execute("SELECT scheduled_session_id FROM attendance ORDER BY id")], occurrence_ids)
            result = self._forecast(con, sid, subject)
            self.assertFalse(result.definitive)
            self.assertEqual((result.attended, result.completed), (0, 0))
            self.assertEqual(set(result.review_ids["ambiguous_linked_attendance"]), set(attendance_ids))
            self.assertEqual(set(result.review_ids["duplicate_schedule_identity"]), set(occurrence_ids))
        backup_database(path, backup)
        restore_database(backup, restored, keep_current=False)
        with get_connection(restored) as con:
            result = self._forecast(con, sid, subject)
            self.assertFalse(result.definitive)
            self.assertEqual((result.attended, result.completed), (0, 0))
            self.assertEqual(set(result.review_ids["ambiguous_linked_attendance"]), set(attendance_ids))

    def test_explicit_user_reconciliation_restores_only_selected_trusted_record(self):
        path = self.root / "p036-explicit-reconciliation.db"
        day = self.today - timedelta(days=1)
        sid, subject, occurrence_ids, attendance_ids, _ = self.make_legacy_v4(
            path, day=day, linked_attendance=True,
        )
        with self._upgrade(path) as con:
            initial = self._forecast(con, sid, subject)
            self.assertEqual((initial.attended, initial.completed), (0, 0))
            # Explicit user decision: remove the selected duplicate outcome,
            # then cancel its occurrence. No record is auto-selected or merged.
            delete_attendance(con, attendance_ids[0])
            cancel_session(con, occurrence_ids[0], "User selected the other duplicate as canonical")
            final = self._forecast(con, sid, subject)
            self.assertTrue(final.definitive, final.review_reasons)
            self.assertEqual((final.attended, final.completed), (1, 1))
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attendance WHERE id=?", (attendance_ids[1],)).fetchone()[0], 1)
            self.assertEqual(con.execute("SELECT scheduled_session_id FROM attendance WHERE id=?", (attendance_ids[1],)).fetchone()[0], occurrence_ids[1])

    def test_ambiguous_linked_rows_do_not_suppress_unrelated_kind_scope(self):
        path = self.root / "p036-unrelated-kind.db"
        day = self.today - timedelta(days=1)
        sid, subject, occurrence_ids, attendance_ids, _ = self.make_legacy_v4(
            path, day=day, linked_attendance=True,
        )
        with self._upgrade(path) as con:
            lab_id = add_additional_session(con, "R2 Mathematics", scheduled_on=self.start,
                                            starts_at="13:00", ends_at="14:00", kind="lab")
            class_result = self._forecast(con, sid, subject, kind="class")
            lab_result = self._forecast(con, sid, subject, kind="lab")
            self.assertFalse(class_result.definitive)
            self.assertEqual(set(class_result.review_ids["ambiguous_linked_attendance"]), set(attendance_ids))
            self.assertTrue(lab_result.definitive, lab_result.review_reasons)
            self.assertEqual(lab_result.remaining, 1)
            self.assertNotEqual(lab_id, occurrence_ids[0])

    def test_unambiguous_scheduled_attendance_still_logs_and_links(self):
        with self.open() as con:
            from pulsecli.timetable import add_additional_session
            today_semester = add_semester(con, "Today Semester", self.today, self.today + timedelta(days=7))
            add_subject(con, "Today Mathematics", semester_name="Today Semester")
            occurrence_id = add_additional_session(
                con, "Today Mathematics", scheduled_on=self.today,
                starts_at="09:00", ends_at="10:00", semester_id=today_semester,
            )
            record = log_attendance(con, "Today Mathematics", "attended", occurred_on=self.today,
                                    scheduled_session_id=occurrence_id)
            linked = con.execute("SELECT scheduled_session_id FROM attendance WHERE id=?", (record,)).fetchone()[0]
            self.assertEqual(linked, occurrence_id)

    def test_unlink_and_delete_remain_available_for_legacy_quarantined_links(self):
        path = self.root / "p036-unlink-delete.db"
        day = self.today - timedelta(days=1)
        sid, subject, occurrences, attendance_ids, _ = self.make_legacy_v4(
            path, day=day, linked_attendance=True,
        )
        with self._upgrade(path) as con:
            edit_attendance(con, attendance_ids[0], unlink_scheduled_session=True)
            self.assertIsNone(con.execute("SELECT scheduled_session_id FROM attendance WHERE id=?", (attendance_ids[0],)).fetchone()[0])
            delete_attendance(con, attendance_ids[1])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 1)
            # Unlinking a quarantined link returns its attendance identity to
            # unresolved. The user's explicit session reconciliation is required
            # before the row may be linked to the surviving occurrence.
            self.assertIsNone(con.execute(
                "SELECT session_number FROM attendance WHERE id=?", (attendance_ids[0],)
            ).fetchone()[0])
            cancel_session(con, occurrences[1], "User reviewed and removed duplicate attendance")
            reconcile_attendance_session(con, attendance_ids[0], 1)
            link_attendance_to_scheduled_session(con, attendance_ids[0], occurrences[0])
            result = self._forecast(con, sid, subject)
            self.assertTrue(result.definitive, result.review_reasons)
            self.assertEqual((result.attended, result.completed), (1, 1))


if __name__ == "__main__":
    unittest.main()
