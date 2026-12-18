"""PULSE-M01-R2 focused regression tests."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import os
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from contextlib import closing

from pulsecli.academics import add_semester
from pulsecli.attendance import (
    add_subject, attendance_data_quality, calculate_safety, log_attendance,
    reconcile_attendance_session, summarize_attendance,
)
from pulsecli.dashboard import classify_attendance
from pulsecli.database import (
    PulseDatabaseError, _validate_database_file, backup_database,
    get_connection, restore_database,
)
from pulsecli.study import save_study_session


class M01R2AttendanceTrustTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "pulse.db"
        with get_connection(self.db) as con:
            self.sid = add_subject(con, "Math")

    def tearDown(self):
        self.tmp.cleanup()

    def test_unresolved_attendance_is_not_in_trusted_totals(self):
        with get_connection(self.db) as con:
            con.execute(
                "INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES (?,?,?,?,?)",
                (self.sid, "class", "attended", date.today().isoformat(), "legacy"),
            )
            log_attendance(con, "Math", "skipped")
            summary = summarize_attendance(con, self.sid, "class")
            self.assertEqual((summary.total, summary.attended, summary.skipped), (1, 0, 1))
            self.assertEqual(summary.unresolved_records, 1)
            self.assertEqual(classify_attendance(summary)[0], "DATA REVIEW")

    def test_only_resolved_records_keep_existing_trusted_behavior(self):
        with get_connection(self.db) as con:
            log_attendance(con, "Math", "attended")
            summary = summarize_attendance(con, self.sid)
            self.assertEqual((summary.total, summary.attended, summary.unresolved_records), (1, 1, 0))
            self.assertEqual(classify_attendance(summary)[0], "ON TRACK")

    def test_cli_report_suppresses_forecast_and_lists_unresolved_record_id(self):
        from typer.testing import CliRunner
        from pulsecli.cli import app
        with get_connection(self.db) as con:
            cur = con.execute(
                "INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES (?,?,?,?,?)",
                (self.sid, "class", "attended", date.today().isoformat(), "legacy"),
            )
            rid = cur.lastrowid
        result = CliRunner().invoke(app, ["--db", str(self.db), "attendance", "report"])
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("REVIEW", result.stdout)
        self.assertIn(f"#{rid}", result.stdout)
        self.assertIn("trusted resolved sessions", result.stdout)

    def test_unresolved_class_and_lab_ids_are_scoped(self):
        with get_connection(self.db) as con:
            ids = []
            for kind in ("class", "lab", "class"):
                cur = con.execute(
                    "INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES (?,?,?,?,?)",
                    (self.sid, kind, "attended", date.today().isoformat(), "legacy"),
                )
                ids.append(cur.lastrowid)
            quality = attendance_data_quality(con)
            self.assertEqual(quality["unresolved_legacy_ids"], ids)
            self.assertEqual(quality["by_subject"][self.sid]["class"], [ids[0], ids[2]])
            self.assertEqual(quality["by_subject"][self.sid]["lab"], [ids[1]])
            summary = summarize_attendance(con, self.sid)
            self.assertEqual((summary.total, summary.unresolved_records), (0, 3))

    def test_stats_dashboard_explains_unresolved_only_history(self):
        from typer.testing import CliRunner
        from pulsecli.cli import app
        with get_connection(self.db) as con:
            cur = con.execute(
                "INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES (?,?,?,?,?)",
                (self.sid, "class", "attended", date.today().isoformat(), "legacy"),
            )
            rid = cur.lastrowid
        result = CliRunner().invoke(app, ["--db", str(self.db), "stats"])
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("No trusted totals", result.stdout)
        self.assertIn(f"#{rid}", result.stdout)

    def test_reconciling_last_unresolved_record_restores_trusted_classification(self):
        with get_connection(self.db) as con:
            cur = con.execute(
                "INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES (?,?,?,?,?)",
                (self.sid, "class", "attended", date.today().isoformat(), "legacy"),
            )
            rid = cur.lastrowid
            summary = summarize_attendance(con, self.sid)
            self.assertEqual(summary.unresolved_records, 1)
            reconcile_attendance_session(con, rid, 1)
            summary = summarize_attendance(con, self.sid)
            self.assertEqual((summary.total, summary.unresolved_records), (1, 0))
            self.assertEqual(classify_attendance(summary)[0], "ON TRACK")

    def test_unresolved_and_resolved_same_group_is_explicitly_reported(self):
        with get_connection(self.db) as con:
            con.execute(
                "INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES (?,?,?,?,?)",
                (self.sid, "class", "attended", date.today().isoformat(), "legacy"),
            )
            log_attendance(con, "Math", "skipped", kind="class")
            quality = attendance_data_quality(con)
            self.assertEqual(len(quality["resolved_collision_groups"]), 1)
            self.assertEqual(quality["resolved_collision_groups"][0]["resolved_ids"], [2])

    def test_invalid_and_future_legacy_dates_are_not_trusted(self):
        with get_connection(self.db) as con:
            con.execute(
                "INSERT INTO attendance(subject_id,kind,status,occurred_on,note,session_number) VALUES (?,?,?,?,?,?)",
                (self.sid, "class", "attended", "not-a-date", "legacy", 1),
            )
            con.execute(
                "INSERT INTO attendance(subject_id,kind,status,occurred_on,note,session_number) VALUES (?,?,?,?,?,?)",
                (self.sid, "class", "attended", (date.today()+timedelta(days=1)).isoformat(), "legacy", 2),
            )
            summary = summarize_attendance(con, self.sid)
            self.assertEqual(summary.total, 0)
            quality = attendance_data_quality(con)
            self.assertEqual(len(quality["malformed_ids"]), 1)
            self.assertEqual(len(quality["future_ids"]), 1)


class M01R2SchemaAndCoordinationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "pulse.db"
        with get_connection(self.db):
            pass

    def tearDown(self):
        self.tmp.cleanup()

    def test_weakened_partial_unique_index_is_rejected(self):
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute("DROP INDEX idx_attendance_session_unique")
            con.execute("""CREATE UNIQUE INDEX idx_attendance_session_unique
                ON attendance(subject_id,occurred_on,kind,session_number)
                WHERE session_number IS NOT NULL AND kind='class'""")
        with self.assertRaises(PulseDatabaseError):
            _validate_database_file(self.db)

    def test_unexpected_silent_insert_trigger_is_rejected(self):
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute("""CREATE TRIGGER suppress_attendance BEFORE INSERT ON attendance
                BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(PulseDatabaseError):
            _validate_database_file(self.db)

    def test_unexpected_mutating_trigger_is_rejected(self):
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute("""CREATE TRIGGER rewrite_attendance AFTER INSERT ON attendance
                BEGIN UPDATE attendance SET status='skipped' WHERE id=NEW.id; END""")
        with self.assertRaises(PulseDatabaseError):
            _validate_database_file(self.db)

    def test_backup_rejects_schema_with_unexpected_view(self):
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute("CREATE VIEW attendance_view AS SELECT * FROM attendance")
        with self.assertRaises(PulseDatabaseError):
            backup_database(self.db, Path(self.tmp.name) / "bad-copy.db")

    def test_restore_rejects_weakened_schema_without_touching_active_database(self):
        backup = Path(self.tmp.name) / "backup.db"
        backup_database(self.db, backup)
        with closing(sqlite3.connect(backup)) as con, con:
            con.execute("DROP INDEX idx_attendance_session_unique")
            con.execute("""CREATE UNIQUE INDEX idx_attendance_session_unique
                ON attendance(subject_id,occurred_on,kind,session_number)
                WHERE session_number IS NOT NULL AND kind='class'""")
        with get_connection(self.db) as con:
            sid = add_subject(con, "Keep me")
        with self.assertRaises(PulseDatabaseError):
            restore_database(backup, self.db)
        with get_connection(self.db) as con:
            self.assertIsNotNone(con.execute("SELECT id FROM subjects WHERE id=?", (sid,)).fetchone())

    def test_operation_lock_is_reentrant_for_nested_same_thread_calls(self):
        import pulsecli.database as dbmod
        with dbmod._database_operation_lock(self.db):
            with dbmod._database_operation_lock(self.db):
                self.assertTrue(self.db.exists())

    def test_cooperating_writer_cannot_enter_restore_critical_section(self):
        import pulsecli.database as dbmod
        old_timeout = dbmod._LOCK_TIMEOUT_SECONDS
        dbmod._LOCK_TIMEOUT_SECONDS = 0.15
        try:
            outcome = []
            ready = threading.Event()
            def writer():
                ready.set()
                try:
                    with get_connection(self.db) as con:
                        add_subject(con, "Racing write")
                    outcome.append("committed")
                except PulseDatabaseError:
                    outcome.append("blocked")
            with dbmod._database_operation_lock(self.db):
                thread = threading.Thread(target=writer)
                thread.start()
                ready.wait(1)
                thread.join(2)
            self.assertEqual(outcome, ["blocked"])
            with get_connection(self.db) as con:
                self.assertIsNone(con.execute("SELECT id FROM subjects WHERE name='Racing write'").fetchone())
        finally:
            dbmod._LOCK_TIMEOUT_SECONDS = old_timeout

    def test_interprocess_lock_blocks_a_second_pulsecli_process(self):
        import pulsecli.database as dbmod
        old_timeout = dbmod._LOCK_TIMEOUT_SECONDS
        dbmod._LOCK_TIMEOUT_SECONDS = 0.2
        script = """
import sys
import pulsecli.database as dbmod
from pulsecli.database import get_connection, PulseDatabaseError
dbmod._LOCK_TIMEOUT_SECONDS = 0.2
try:
    with get_connection(sys.argv[1]):
        print('entered')
except PulseDatabaseError:
    print('blocked')
"""
        env = dict(os.environ)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
        try:
            with dbmod._database_operation_lock(self.db):
                result = subprocess.run([sys.executable, "-c", script, str(self.db)],
                                        env=env, text=True, capture_output=True, timeout=10)
            self.assertEqual(result.stdout.strip(), "blocked", result.stderr)
        finally:
            dbmod._LOCK_TIMEOUT_SECONDS = old_timeout

    def test_migration_backup_and_migration_share_one_operation_lock(self):
        import pulsecli.database as dbmod
        from unittest.mock import patch
        v2 = Path(self.tmp.name) / "legacy-v2.db"
        raw = sqlite3.connect(v2)
        raw.row_factory = sqlite3.Row
        raw.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        dbmod._migration_1(raw)
        raw.execute("INSERT INTO schema_migrations(version,name) VALUES (1,'initial_schema')")
        dbmod._migration_2(raw)
        raw.execute("INSERT INTO schema_migrations(version,name) VALUES (2,'academic_record_integrity')")
        raw.execute("PRAGMA user_version=2")
        raw.commit()
        raw.close()
        copied = []
        backup_ready = threading.Event()
        continue_migration = threading.Event()
        original = dbmod._automatic_backup
        def pause_after_backup(connection, path, version):
            backup = original(connection, path, version)
            copied.append(backup)
            backup_ready.set()
            if not continue_migration.wait(3):
                raise RuntimeError("test migration gate timed out")
            return backup
        writer_outcome = []
        old_timeout = dbmod._LOCK_TIMEOUT_SECONDS
        dbmod._LOCK_TIMEOUT_SECONDS = 0.15
        with patch.object(dbmod, "_automatic_backup", side_effect=pause_after_backup):
            migration = threading.Thread(target=lambda: self._migrate_db(v2))
            migration.start()
            self.assertTrue(backup_ready.wait(2))
            def writer():
                try:
                    with get_connection(v2) as con:
                        add_subject(con, "Concurrent")
                    writer_outcome.append("committed")
                except PulseDatabaseError:
                    writer_outcome.append("blocked")
            writer_thread = threading.Thread(target=writer)
            writer_thread.start()
            writer_thread.join(2)
            continue_migration.set()
            migration.join(3)
        dbmod._LOCK_TIMEOUT_SECONDS = old_timeout
        self.assertFalse(migration.is_alive())
        self.assertEqual(writer_outcome, ["blocked"])
        self.assertEqual(len(copied), 1)
        backup_con = sqlite3.connect(copied[0])
        try:
            self.assertEqual(backup_con.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(backup_con.execute("SELECT COUNT(*) FROM subjects").fetchone()[0], 0)
        finally:
            backup_con.close()

    def _migrate_db(self, path):
        with get_connection(path):
            pass

    def test_exact_restore_safety_snapshot_interleaving_blocks_writer(self):
        import pulsecli.database as dbmod
        from unittest.mock import patch
        source = Path(self.tmp.name) / "restore-source.db"
        with get_connection(self.db) as con:
            add_subject(con, "Pre-restore")
        with get_connection(source) as con:
            add_subject(con, "From backup")
        safety_ready = threading.Event()
        allow_replace = threading.Event()
        safety_files = []
        restore_errors = []
        writer_outcome = []
        original_backup = dbmod._backup_database_unlocked
        old_timeout = dbmod._LOCK_TIMEOUT_SECONDS
        dbmod._LOCK_TIMEOUT_SECONDS = 0.15

        def pause_after_safety_copy(source_path, destination_path, *, overwrite=False):
            result = original_backup(source_path, destination_path, overwrite=overwrite)
            if ".pre-restore-" in str(destination_path):
                safety_files.append(result)
                safety_ready.set()
                if not allow_replace.wait(3):
                    raise RuntimeError("restore test gate timed out")
            return result

        def do_restore():
            try:
                restore_database(source, self.db)
            except Exception as exc:
                restore_errors.append(exc)

        def do_write():
            try:
                with get_connection(self.db) as con:
                    add_subject(con, "Interleaved")
                writer_outcome.append("committed")
            except PulseDatabaseError:
                writer_outcome.append("blocked")

        try:
            with patch.object(dbmod, "_backup_database_unlocked", side_effect=pause_after_safety_copy):
                restoring = threading.Thread(target=do_restore)
                restoring.start()
                self.assertTrue(safety_ready.wait(2))
                writer = threading.Thread(target=do_write)
                writer.start()
                writer.join(2)
                self.assertEqual(writer_outcome, ["blocked"])
                allow_replace.set()
                restoring.join(4)
            self.assertFalse(restoring.is_alive())
            self.assertEqual(restore_errors, [])
            self.assertEqual(len(safety_files), 1)
            safety_con = sqlite3.connect(safety_files[0])
            try:
                names = {row[0] for row in safety_con.execute("SELECT name FROM subjects")}
                self.assertEqual(names, {"Pre-restore"})
            finally:
                safety_con.close()
            with get_connection(self.db) as con:
                names = {row[0] for row in con.execute("SELECT name FROM subjects")}
                self.assertEqual(names, {"From backup"})
        finally:
            allow_replace.set()
            dbmod._LOCK_TIMEOUT_SECONDS = old_timeout

    def test_current_semester_is_atomic_when_duplicate_is_caught_inside_transaction(self):
        with get_connection(self.db) as con:
            first = add_semester(con, "Semester A", make_current=True)
            add_semester(con, "Semester B")
            with self.assertRaises(ValueError):
                add_semester(con, "Semester B", make_current=True)
            current = con.execute("SELECT id FROM semesters WHERE is_current=1").fetchone()
            self.assertEqual(current["id"], first)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM semesters").fetchone()[0], 2)


class M01R2StudyClockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "pulse.db"
        with get_connection(self.db):
            pass

    def tearDown(self):
        self.tmp.cleanup()

    def test_future_measured_timer_timestamps_are_rejected_against_mock_clock(self):
        with get_connection(self.db) as con:
            now = datetime(2026, 11, 26, 10, 0, 0)
            future_start = now + timedelta(minutes=1)
            with self.assertRaisesRegex(ValueError, "future"):
                save_study_session(con, "Python", 60, future_start,
                                   future_start + timedelta(seconds=60), now=now)

    def test_future_timer_timestamp_is_reported_as_future_data_quality(self):
        from pulsecli.study import study_data_quality
        with get_connection(self.db) as con:
            now = datetime.now().replace(microsecond=0)
            start = now + timedelta(minutes=2)
            end = start + timedelta(seconds=60)
            con.execute(
                """INSERT INTO study_sessions(topic,topic_key,duration_seconds,started_at,ended_at,session_date,entry_method)
                   VALUES ('Python','python',60,?,?,?,'legacy')""",
                (start.isoformat(), end.isoformat(), date.today().isoformat()),
            )
            quality = study_data_quality(con)
            self.assertEqual(quality['future_timestamp_ids'], [1])

    def test_aware_elapsed_time_uses_absolute_instants_across_offsets(self):
        with get_connection(self.db) as con:
            start = datetime(2026, 11, 26, 10, 0, tzinfo=timezone(timedelta(hours=2)))
            end = datetime(2026, 11, 26, 9, 1, tzinfo=timezone(timedelta(hours=1)))
            now = datetime(2026, 11, 26, 12, 0, tzinfo=timezone(timedelta(hours=2)))
            rid = save_study_session(con, "Python", 60, start, end, now=now)
            self.assertGreater(rid, 0)

    def test_future_timer_timestamp_is_rejected_when_validating_backup(self):
        with get_connection(self.db) as con:
            start = datetime.now().replace(microsecond=0) + timedelta(minutes=1)
            end = start + timedelta(seconds=60)
            con.execute(
                """INSERT INTO study_sessions(topic,topic_key,duration_seconds,started_at,ended_at,session_date,entry_method)
                   VALUES ('Python','python',60,?,?,?,'timer')""",
                (start.isoformat(), end.isoformat(), date.today().isoformat()),
            )
        with self.assertRaises(PulseDatabaseError):
            _validate_database_file(self.db)

    def test_timezone_aware_future_timer_is_rejected_by_absolute_instant(self):
        with get_connection(self.db) as con:
            now = datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc)
            start = now + timedelta(seconds=1)
            with self.assertRaisesRegex(ValueError, "future"):
                save_study_session(con, "Python", 60, start, start + timedelta(seconds=60), now=now)


if __name__ == "__main__":
    unittest.main()
