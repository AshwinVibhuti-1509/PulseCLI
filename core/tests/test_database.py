"""SQLite migration, academic data, record integrity, and backup tests."""

import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from pulsecli.academics import add_semester, list_semesters, set_current_semester, update_subject
from pulsecli.attendance import (
    add_subject,
    attendance_history,
    delete_attendance,
    edit_attendance,
    log_attendance,
    summarize_attendance,
)
from pulsecli.database import (
    LATEST_SCHEMA_VERSION,
    PulseDatabaseError,
    backup_database,
    get_connection,
    restore_database,
    schema_status,
)
from pulsecli.settings import get_attendance_targets, set_attendance_targets
from pulsecli.study import current_streak, log_manual_session, study_totals_by_topic


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "test.db"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_attendance_round_trip(self) -> None:
        with get_connection(self.db_path) as connection:
            subject_id = add_subject(connection, "Mathematics")
            log_attendance(connection, "Mathematics", "attended", "class", date(2026, 11, 24))
            log_attendance(connection, "Mathematics", "skipped", "lab", date(2026, 11, 24))
            summary = summarize_attendance(connection)
            class_summary = summarize_attendance(connection, subject_id=subject_id, kind="class")
            lab_summary = summarize_attendance(connection, subject_id=subject_id, kind="lab")
            self.assertEqual((summary.attended, summary.skipped, summary.total), (1, 1, 2))
            self.assertEqual((class_summary.attended, class_summary.total), (1, 1))
            self.assertEqual((lab_summary.skipped, lab_summary.total), (1, 1))

    def test_study_log_round_trip(self) -> None:
        with get_connection(self.db_path) as connection:
            log_manual_session(connection, "Python", 45, date(2026, 11, 24))
            rows = study_totals_by_topic(connection, date(2026, 11, 24), date(2026, 11, 24))
            self.assertEqual(rows[0]["topic"], "Python")
            self.assertEqual(rows[0]["seconds"], 2700)

    def test_current_streak_counts_consecutive_days(self) -> None:
        with get_connection(self.db_path) as connection:
            log_manual_session(connection, "Python", 30, date(2026, 11, 22))
            log_manual_session(connection, "Python", 30, date(2026, 11, 23))
            log_manual_session(connection, "Math", 30, date(2026, 11, 24))
            self.assertEqual(current_streak(connection, date(2026, 11, 24)), 3)
            self.assertEqual(current_streak(connection, date(2026, 11, 25)), 0)

    def test_future_schema_database_is_rejected_without_modification(self) -> None:
        future = self.root / "future.db"
        raw = sqlite3.connect(future)
        raw.execute("PRAGMA user_version = 999")
        raw.commit()
        raw.close()
        with self.assertRaises(PulseDatabaseError):
            with get_connection(future):
                pass
        check = sqlite3.connect(future)
        tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        check.close()
        self.assertNotIn("schema_migrations", tables)

    def test_new_database_has_latest_schema_and_default_targets(self) -> None:
        with get_connection(self.db_path) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            self.assertEqual(version, LATEST_SCHEMA_VERSION)
            self.assertEqual(get_attendance_targets(connection), (85, 75))
            self.assertEqual([r["version"] for r in schema_status(connection)], [1, 2, 3, 4, 5])

    def test_legacy_v1_database_migrates_without_losing_records_or_ids(self) -> None:
        legacy = self.root / "legacy.db"
        raw = sqlite3.connect(legacy)
        raw.executescript(
            """
            CREATE TABLE subjects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE attendance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK (kind IN ('class', 'lab')),
                status TEXT NOT NULL CHECK (status IN ('attended', 'skipped')),
                occurred_on TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE study_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT NOT NULL COLLATE NOCASE,
                duration_seconds INTEGER NOT NULL CHECK (duration_seconds > 0),
                started_at TEXT NOT NULL,
                ended_at TEXT NOT NULL,
                session_date TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX idx_attendance_subject_date ON attendance(subject_id, occurred_on);
            CREATE INDEX idx_study_date ON study_sessions(session_date);
            CREATE INDEX idx_study_topic ON study_sessions(topic);
            INSERT INTO subjects(id, name) VALUES (9, 'Legacy Mathematics');
            INSERT INTO attendance(id, subject_id, kind, status, occurred_on, note)
                VALUES (42, 9, 'class', 'attended', '2026-11-20', 'retained note');
            INSERT INTO study_sessions(id, topic, duration_seconds, started_at, ended_at, session_date)
                VALUES (7, 'C++', 1800, '2026-11-20T10:00:00', '2026-11-20T10:30:00', '2026-11-20');
            """
        )
        raw.commit()
        raw.close()

        with get_connection(legacy) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 5)
            subject = connection.execute("SELECT id, name, code, semester_id FROM subjects").fetchone()
            record = connection.execute("SELECT id, note FROM attendance").fetchone()
            study = connection.execute("SELECT id, topic, duration_seconds FROM study_sessions").fetchone()
            self.assertEqual((subject["id"], subject["name"], subject["code"], subject["semester_id"]), (9, "Legacy Mathematics", None, None))
            self.assertEqual((record["id"], record["note"]), (42, "retained note"))
            self.assertEqual((study["id"], study["topic"], study["duration_seconds"]), (7, "C++", 1800))
            migrations = schema_status(connection)
            self.assertEqual(migrations[0]["name"], "legacy_v1_baseline")
            self.assertEqual(migrations[-1]["version"], 5)

    def test_attendance_ids_are_stable_through_correction(self) -> None:
        with get_connection(self.db_path) as connection:
            add_subject(connection, "Physics")
            record_id = log_attendance(connection, "Physics", "skipped")
            edit_attendance(connection, record_id, status="attended", note="Corrected")
            row = attendance_history(connection)[0]
            self.assertEqual(row["record_id"], record_id)
            self.assertEqual(row["status"], "attended")
            self.assertEqual(row["note"], "Corrected")

    def test_autoincrement_record_ids_are_not_reused_after_delete(self) -> None:
        with get_connection(self.db_path) as connection:
            add_subject(connection, "Algebra")
            first_id = log_attendance(connection, "Algebra", "attended")
            delete_attendance(connection, first_id)
            second_id = log_attendance(connection, "Algebra", "attended")
            self.assertGreater(second_id, first_id)

    def test_attendance_keeps_semester_snapshot_when_subject_is_moved(self) -> None:
        with get_connection(self.db_path) as connection:
            add_semester(connection, "Semester 1")
            add_semester(connection, "Semester 2")
            add_subject(connection, "Algorithms", semester_name="Semester 1")
            original_id = log_attendance(connection, "Algorithms", "attended")
            update_subject(connection, "Algorithms", semester_name="Semester 2")
            new_id = log_attendance(connection, "Algorithms", "attended", session_number=2)
            history = {row["record_id"]: row["semester"] for row in attendance_history(connection)}
            self.assertEqual(history[original_id], "Semester 1")
            self.assertEqual(history[new_id], "Semester 2")

    def test_delete_only_removes_requested_record(self) -> None:
        with get_connection(self.db_path) as connection:
            add_subject(connection, "Chemistry")
            first_id = log_attendance(connection, "Chemistry", "attended")
            second_id = log_attendance(connection, "Chemistry", "skipped", session_number=2)
            self.assertEqual(delete_attendance(connection, first_id), first_id)
            remaining = attendance_history(connection)
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0]["record_id"], second_id)
            with self.assertRaises(ValueError):
                delete_attendance(connection, first_id)

    def test_correction_requires_a_real_record_and_a_change(self) -> None:
        with get_connection(self.db_path) as connection:
            with self.assertRaises(ValueError):
                edit_attendance(connection, 999, status="attended")
            add_subject(connection, "Chemistry")
            record_id = log_attendance(connection, "Chemistry", "attended")
            with self.assertRaises(ValueError):
                edit_attendance(connection, record_id)
            with self.assertRaises(ValueError):
                edit_attendance(connection, record_id, status="absent")

    def test_semesters_codes_and_assignment(self) -> None:
        with get_connection(self.db_path) as connection:
            add_semester(connection, "Semester 3", date(2026, 8, 1), date(2026, 12, 31), True)
            add_subject(connection, "Data Structures", code="cs203", semester_name="Semester 3")
            subject = connection.execute(
                "SELECT code, semester_id FROM subjects WHERE name = 'Data Structures'"
            ).fetchone()
            self.assertEqual(subject["code"], "CS203")
            self.assertIsNotNone(subject["semester_id"])
            semesters = list_semesters(connection)
            self.assertEqual(len(semesters), 1)
            self.assertEqual(semesters[0]["is_current"], 1)
            add_semester(connection, "Semester 4")
            set_current_semester(connection, "Semester 4")
            current = connection.execute("SELECT name FROM semesters WHERE is_current = 1").fetchone()
            self.assertEqual(current["name"], "Semester 4")

    def test_duplicate_subject_codes_rejected(self) -> None:
        with get_connection(self.db_path) as connection:
            add_subject(connection, "Physics", code="PHY101")
            with self.assertRaises(ValueError):
                add_subject(connection, "Physics Lab", code="phy101")
            with self.assertRaises(ValueError):
                add_subject(connection, "Invalid Code", code="NO SPACES")

    def test_semester_dates_and_assignment_are_validated(self) -> None:
        with get_connection(self.db_path) as connection:
            with self.assertRaises(ValueError):
                add_semester(connection, "Invalid", date(2026, 12, 1), date(2026, 1, 1))
            with self.assertRaises(ValueError):
                add_semester(connection, "Incomplete", date(2026, 1, 1), None)
            with self.assertRaises(ValueError):
                add_subject(connection, "No Such Semester", semester_name="Unknown")

    def test_thresholds_are_configurable_and_validated(self) -> None:
        with get_connection(self.db_path) as connection:
            self.assertEqual(get_attendance_targets(connection), (85, 75))
            self.assertEqual(set_attendance_targets(connection, 90, 80), (90, 80))
            self.assertEqual(get_attendance_targets(connection), (90, 80))
            with self.assertRaises(ValueError):
                set_attendance_targets(connection, 80, 80)
            with self.assertRaises(ValueError):
                set_attendance_targets(connection, 100, 75)
            with self.assertRaises(ValueError):
                set_attendance_targets(connection, 85.5, 75)

    def test_backup_and_restore_are_validated_and_preserve_pre_restore_copy(self) -> None:
        backup = self.root / "backup with spaces.db"
        with get_connection(self.db_path) as connection:
            add_subject(connection, "Original Subject")
            log_attendance(connection, "Original Subject", "attended")
        backup_database(self.db_path, backup)
        with get_connection(self.db_path) as connection:
            add_subject(connection, "Temporary Subject")
        restored, safety_copy = restore_database(backup, self.db_path)
        self.assertEqual(restored, self.db_path.resolve())
        self.assertIsNotNone(safety_copy)
        self.assertTrue(safety_copy and safety_copy.exists())
        with get_connection(self.db_path) as connection:
            names = [r["name"] for r in connection.execute("SELECT name FROM subjects ORDER BY name").fetchall()]
            history = attendance_history(connection)
        self.assertEqual(names, ["Original Subject"])
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["record_id"], 1)

    def test_invalid_backup_is_rejected_without_touching_live_database(self) -> None:
        invalid = self.root / "invalid.db"
        invalid.write_text("this is not SQLite", encoding="utf-8")
        with get_connection(self.db_path) as connection:
            add_subject(connection, "Keep Me")
        with self.assertRaises(PulseDatabaseError):
            restore_database(invalid, self.db_path)
        with get_connection(self.db_path) as connection:
            row = connection.execute("SELECT name FROM subjects").fetchone()
        self.assertEqual(row["name"], "Keep Me")

    def test_valid_backup_can_replace_a_corrupt_database_safely(self) -> None:
        good_db = self.root / "good.db"
        corrupt_db = self.root / "broken.db"
        backup = self.root / "recover.db"
        with get_connection(good_db) as connection:
            add_subject(connection, "Recoverable")
        backup_database(good_db, backup)
        corrupt_db.write_bytes(b"not a SQLite database")

        restored, safety_copy = restore_database(backup, corrupt_db)
        self.assertEqual(restored, corrupt_db.resolve())
        self.assertTrue(safety_copy and safety_copy.exists())
        self.assertEqual(safety_copy.read_bytes(), b"not a SQLite database")
        with get_connection(corrupt_db) as connection:
            row = connection.execute("SELECT name FROM subjects").fetchone()
        self.assertEqual(row["name"], "Recoverable")

    def test_backup_refuses_overwrite_unless_requested(self) -> None:
        backup = self.root / "backup with spaces.db"
        with get_connection(self.db_path):
            pass
        backup_database(self.db_path, backup)
        with self.assertRaises(PulseDatabaseError):
            backup_database(self.db_path, backup)
        backup_database(self.db_path, backup, overwrite=True)


if __name__ == "__main__":
    unittest.main()
