"""PULSE-M01-R1 regression coverage for the independent audit findings."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from rich.console import Console
from typer.testing import CliRunner

from contextlib import closing

from pulsecli.academics import add_semester, create_subject, rename_subject, subject_name_collisions
from pulsecli.attendance import (
    add_subject, attendance_data_quality, attendance_history, edit_attendance,
    log_attendance, reconcile_attendance_session, summarize_attendance,
)
from pulsecli.cli import app
from pulsecli.dashboard import classify_attendance, build_weekly_stats, render_dashboard
from pulsecli.database import (
    PulseDatabaseError, _migration_1, _migration_2, backup_database,
    get_connection, get_readonly_connection, restore_database,
)
from pulsecli.study import (
    _timer_panel, delete_study_session, edit_study_session, log_manual_session,
    run_pomodoro, save_study_session, study_data_quality, study_history,
    study_totals_by_topic,
)


def create_v2_database(path: Path, *, add_data: bool = True) -> None:
    """Build the released v1.1.0 (schema v2) shape, not the new schema."""
    con = sqlite3.connect(path)
    con.execute('PRAGMA foreign_keys=ON')
    con.execute('BEGIN')
    _migration_1(con)
    _migration_2(con)
    con.execute("INSERT INTO schema_migrations(version,name) VALUES (1,'initial_schema')")
    con.execute("INSERT INTO schema_migrations(version,name) VALUES (2,'academic_record_integrity')")
    con.execute('PRAGMA user_version=2')
    if add_data:
        con.execute("INSERT INTO subjects(id,name,code) VALUES (17,'Électro','ELEC17')")
        con.execute("INSERT INTO attendance(id,subject_id,kind,status,occurred_on,note) VALUES (73,17,'class','attended','2026-11-24','legacy entry')")
        con.execute("INSERT INTO study_sessions(id,topic,duration_seconds,started_at,ended_at,session_date,created_at) VALUES (55,'C++',1800,'2026-11-24T10:00:00','2026-11-24T10:30:00','2026-11-24','2026-11-24 10:30:00')")
        con.execute("UPDATE sqlite_sequence SET seq=111 WHERE name='study_sessions'")
    con.commit()
    con.close()


class AttendanceIdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'attendance.db'

    def tearDown(self):
        self.tmp.cleanup()

    def test_duplicate_real_world_session_is_rejected_and_session_two_allowed(self):
        with get_connection(self.db) as con:
            add_subject(con, 'Mathematics')
            first = log_attendance(con, 'Mathematics', ' ATTENDED ')
            with self.assertRaisesRegex(ValueError, 'already exists'):
                log_attendance(con, 'Mathematics', 'skipped')
            second = log_attendance(con, 'Mathematics', 'skipped', session_number=2)
            self.assertNotEqual(first, second)
            self.assertEqual([r['session_number'] for r in attendance_history(con)], [2, 1])

    def test_database_unique_index_blocks_bypass_duplicate(self):
        with get_connection(self.db) as con:
            sid = add_subject(con, 'Physics')
            log_attendance(con, 'Physics', 'attended')
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("INSERT INTO attendance(subject_id,kind,status,occurred_on,note,session_number) VALUES (?,?,?,?,?,?)",
                            (sid, 'class', 'skipped', date.today().isoformat(), '', 1))

    def test_edit_session_identity_conflict_is_rejected_without_changing_record(self):
        with get_connection(self.db) as con:
            add_subject(con, 'Physics')
            first = log_attendance(con, 'Physics', 'attended', session_number=1)
            second = log_attendance(con, 'Physics', 'skipped', session_number=2)
            with self.assertRaisesRegex(ValueError, 'conflicts'):
                edit_attendance(con, second, session_number=1)
            rows = {r['record_id']: r['session_number'] for r in attendance_history(con)}
            self.assertEqual(rows[first], 1)
            self.assertEqual(rows[second], 2)

    def test_legacy_identity_is_unresolved_until_explicit_reconciliation(self):
        with get_connection(self.db) as con:
            sid = add_subject(con, 'Chemistry')
            con.execute("INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES (?,?,?,?,?)",
                        (sid, 'class', 'attended', date.today().isoformat(), 'legacy'))
            row_id = con.execute('SELECT last_insert_rowid()').fetchone()[0]
            quality = attendance_data_quality(con)
            self.assertEqual(quality['unresolved_legacy_ids'], [row_id])
            reconcile_attendance_session(con, row_id, 1)
            self.assertEqual(attendance_history(con)[0]['session_number'], 1)

    def test_two_ambiguous_legacy_rows_are_preserved_and_flagged(self):
        with get_connection(self.db) as con:
            sid = add_subject(con, 'Chemistry')
            for status in ('attended', 'skipped'):
                con.execute("INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES (?,?,?,?,?)",
                            (sid, 'class', status, date.today().isoformat(), 'legacy'))
            quality = attendance_data_quality(con)
            self.assertEqual(len(quality['unresolved_legacy_ids']), 2)
            self.assertEqual(quality['ambiguous_legacy_groups'], 1)
            reconcile_attendance_session(con, quality['unresolved_legacy_ids'][0], 1)
            with self.assertRaises(ValueError):
                reconcile_attendance_session(con, quality['unresolved_legacy_ids'][1], 1)
            self.assertEqual(con.execute('SELECT COUNT(*) FROM attendance').fetchone()[0], 2)

    def test_attendance_domain_rejects_future_and_datetime_values(self):
        with get_connection(self.db) as con:
            add_subject(con, 'Math')
            with self.assertRaisesRegex(ValueError, 'future'):
                log_attendance(con, 'Math', 'attended', occurred_on=date.today() + timedelta(days=1))
            with self.assertRaisesRegex(ValueError, 'calendar date'):
                log_attendance(con, 'Math', 'attended', occurred_on=datetime.now())
            rid = log_attendance(con, 'Math', 'attended')
            with self.assertRaisesRegex(ValueError, 'future'):
                edit_attendance(con, rid, occurred_on=date.today() + timedelta(days=1))
            self.assertEqual(con.execute('SELECT occurred_on FROM attendance WHERE id=?', (rid,)).fetchone()[0], date.today().isoformat())

    def test_bad_and_future_legacy_dates_are_excluded_from_attendance_totals(self):
        with get_connection(self.db) as con:
            sid = add_subject(con, 'Math')
            log_attendance(con, 'Math', 'attended', occurred_on=date.today())
            con.execute("INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES (?,?,?,?,?)", (sid,'class','skipped','2026-02-30','bad'))
            con.execute("INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES (?,?,?,?,?)", (sid,'class','skipped',(date.today()+timedelta(days=5)).isoformat(),'future'))
            summary = summarize_attendance(con, sid, 'class')
            self.assertEqual((summary.total, summary.attended, summary.skipped, summary.invalid_records), (1,1,0,2))
            quality = attendance_data_quality(con)
            self.assertEqual(len(quality['malformed_ids']), 1)
            self.assertEqual(len(quality['future_ids']), 1)


class StudyValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'study.db'

    def tearDown(self):
        self.tmp.cleanup()

    def test_manual_study_duration_and_topic_validation(self):
        with get_connection(self.db) as con:
            for value in (1.9, True, 0, -1, 1441, '25'):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    log_manual_session(con, 'Python', value)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                log_manual_session(con, '   ', 10)
            with self.assertRaisesRegex(ValueError, 'future'):
                log_manual_session(con, 'Math', 20, date.today()+timedelta(days=1))

    def test_manual_study_rows_have_no_fabricated_timestamps(self):
        with get_connection(self.db) as con:
            log_manual_session(con, 'Python', 30)
            row = con.execute('SELECT started_at,ended_at,entry_method FROM study_sessions').fetchone()
            self.assertEqual(tuple(row), (None, None, 'manual'))

    def test_timer_study_validation_and_real_timestamp_consistency(self):
        with get_connection(self.db) as con:
            start = datetime.now() - timedelta(minutes=5)
            for bad in (1.9, True, 0, 86401):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    save_study_session(con, 'Python', bad, start, start+timedelta(seconds=60))  # type: ignore[arg-type]
            with self.assertRaisesRegex(ValueError, 'precede'):
                save_study_session(con, 'Python', 60, start+timedelta(seconds=60), start)
            with self.assertRaisesRegex(ValueError, 'inconsistent'):
                save_study_session(con, 'Python', 61, start, start+timedelta(seconds=10))
            with self.assertRaises(ValueError):
                save_study_session(con, ' ', 60, start, start+timedelta(seconds=60))

    def test_sqlite_check_rejects_fractional_new_duration(self):
        with get_connection(self.db) as con:
            today = date.today().isoformat()
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("""INSERT INTO study_sessions(topic,topic_key,duration_seconds,started_at,ended_at,session_date,entry_method)
                    VALUES ('bad','bad',1.9,NULL,NULL,?,'manual')""", (today,))
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("""INSERT INTO study_sessions(topic,topic_key,duration_seconds,started_at,ended_at,session_date,entry_method)
                    VALUES ('bad','bad',60,'not-a-time','also-not-a-time',?,'timer')""", (today,))

    def test_legacy_invalid_or_future_study_rows_are_excluded_from_reports(self):
        with get_connection(self.db) as con:
            log_manual_session(con, 'Python', 25, date.today())
            con.execute("INSERT INTO study_sessions(topic,topic_key,duration_seconds,started_at,ended_at,session_date,entry_method) VALUES ('legacy','legacy',1.9,'2026-11-24T12:00:00','2026-11-24T12:00:01','2026-11-24','legacy')")
            future_day = date.today() + timedelta(days=1)
            future_start = datetime.combine(future_day, datetime.min.time()).replace(hour=12)
            future_end = future_start + timedelta(hours=1)
            con.execute(
                "INSERT INTO study_sessions(topic,topic_key,duration_seconds,started_at,ended_at,session_date,entry_method) VALUES ('future','future',3600,?,?,?,'legacy')",
                (future_start.isoformat(), future_end.isoformat(), future_day.isoformat()),
            )
            rows = study_totals_by_topic(con, date(2026,11,1), date(2026,12,31))
            self.assertEqual([(r['topic'],r['seconds']) for r in rows], [('Python',1500)])
            quality = study_data_quality(con)
            self.assertEqual(len(quality['invalid_ids']), 1)
            self.assertEqual(len(quality['future_ids']), 1)

    def test_timer_interruption_is_mocked_and_valid_elapsed_time_is_saved(self):
        class FixedDateTime(datetime):
            calls = 0
            @classmethod
            def now(cls, tz=None):
                cls.calls += 1
                value = datetime(2026, 11, 25, 10, 0, 0) + timedelta(seconds=60 if cls.calls > 1 else 0)
                return cls.fromisoformat(value.isoformat())
        with get_connection(self.db) as con:
            console = Console(record=True, width=120)
            with patch('pulsecli.study.datetime', FixedDateTime), patch('pulsecli.study.run_countdown', return_value=(60, True)):
                elapsed, interrupted = run_pomodoro(con, console, '[/bold]Python', 1, 0)
            self.assertEqual((elapsed, interrupted), (60, True))
            row = con.execute('SELECT topic,duration_seconds,entry_method FROM study_sessions').fetchone()
            self.assertEqual(tuple(row), ('[/bold]Python',60,'timer'))

    def test_timer_panel_treats_topic_as_literal_text(self):
        panel = _timer_panel('[/bold] [bold]valid-looking[/bold] ☃', 2, 5, 'FOCUS')
        console = Console(record=True, width=120)
        console.print(panel)
        self.assertIn('[/bold]', console.export_text())


class MigrationRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_v2_release_database_migrates_to_v3_with_ids_timestamps_and_sequence(self):
        db = self.root / 'released-v1.1.0.db'
        create_v2_database(db)
        with get_connection(db) as con:
            self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0], 5)
            subject = con.execute('SELECT id,name,name_key FROM subjects').fetchone()
            attendance = con.execute('SELECT id,session_number,note FROM attendance').fetchone()
            study = con.execute('SELECT id,topic,duration_seconds,started_at,ended_at,entry_method FROM study_sessions').fetchone()
            seq = con.execute("SELECT seq FROM sqlite_sequence WHERE name='study_sessions'").fetchone()[0]
            self.assertEqual((subject['id'],subject['name'],subject['name_key']), (17,'Électro','électro'))
            self.assertEqual((attendance['id'],attendance['session_number'],attendance['note']), (73,None,'legacy entry'))
            self.assertEqual((study['id'],study['topic'],study['duration_seconds'],study['started_at'],study['ended_at'],study['entry_method']), (55,'C++',1800,'2026-11-24T10:00:00','2026-11-24T10:30:00','legacy'))
            self.assertGreaterEqual(seq,111)
            new_id = log_manual_session(con, 'Python', 20)
            self.assertGreater(new_id,111)
        backups = list(self.root.glob('released-v1.1.0.pre-migration-v2-*.db'))
        self.assertEqual(len(backups), 1)

    def test_v0_migration_fault_is_fully_atomic_and_keeps_verified_backup(self):
        db = self.root / 'legacy-v1.db'
        # Build the released 1.0 schema without a user_version or migration ledger.
        con = sqlite3.connect(db)
        _migration_1(con)
        con.execute("INSERT INTO subjects(id,name) VALUES (7,'Algebra')")
        con.execute("INSERT INTO attendance(id,subject_id,kind,status,occurred_on,note) VALUES (88,7,'class','attended','2026-11-24','old')")
        con.commit(); con.close()
        with patch('pulsecli.database._migration_2', side_effect=RuntimeError('fault injection')):
            with self.assertRaises(PulseDatabaseError):
                with get_connection(db):
                    pass
        raw = sqlite3.connect(db)
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 0)
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(tables, {'subjects','attendance','study_sessions','sqlite_sequence'})
        self.assertEqual(raw.execute('SELECT id,note FROM attendance').fetchone(), (88,'old'))
        raw.close()
        backups = list(self.root.glob('legacy-v1.pre-migration-v0-*.db'))
        self.assertEqual(len(backups), 1)
        check = sqlite3.connect(backups[0])
        self.assertEqual(check.execute('PRAGMA user_version').fetchone()[0], 0)
        check.close()

    def test_v2_migration3_fault_keeps_v2_database_and_backup(self):
        db = self.root / 'v2.db'
        create_v2_database(db)
        before = db.read_bytes()
        with patch('pulsecli.database._migration_3', side_effect=RuntimeError('fault injection')):
            with self.assertRaises(PulseDatabaseError):
                with get_connection(db):
                    pass
        raw = sqlite3.connect(db)
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 2)
        self.assertEqual(raw.execute('SELECT id FROM attendance').fetchone()[0], 73)
        self.assertNotIn('session_number', {r[1] for r in raw.execute('PRAGMA table_info(attendance)')})
        raw.close()
        self.assertEqual(db.read_bytes(), before, 'failed migration must leave the original database bytes unchanged')
        self.assertTrue(list(self.root.glob('v2.pre-migration-v2-*.db')))

    def test_status_inspection_does_not_migrate_v2_database(self):
        db = self.root / 'status-v2.db'
        create_v2_database(db)
        runner = CliRunner()
        result = runner.invoke(app, ['--db', str(db), 'db', 'status'])
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn('Schema: 2 / 5', result.stdout)
        raw = sqlite3.connect(db)
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 2)
        raw.close()

    def test_lookalike_database_without_keys_is_rejected_before_restore(self):
        target = self.root / 'live.db'
        with get_connection(target) as con:
            add_subject(con, 'Keep')
        before = target.read_bytes()
        lookalike = self.root / 'lookalike.db'
        con = sqlite3.connect(lookalike)
        con.executescript('''
          CREATE TABLE subjects(id INTEGER,name TEXT,created_at TEXT,code TEXT,semester_id INTEGER,name_key TEXT);
          CREATE TABLE attendance(id INTEGER,subject_id INTEGER,kind TEXT,status TEXT,occurred_on TEXT,note TEXT,created_at TEXT,semester_id INTEGER,session_number INTEGER);
          CREATE TABLE study_sessions(id INTEGER,topic TEXT,topic_key TEXT,duration_seconds INTEGER,started_at TEXT,ended_at TEXT,session_date TEXT,created_at TEXT,entry_method TEXT);
          CREATE TABLE semesters(id INTEGER,name TEXT,starts_on TEXT,ends_on TEXT,is_current INTEGER,created_at TEXT);
          CREATE TABLE app_settings(setting_key TEXT,setting_value TEXT,updated_at TEXT);
          CREATE TABLE schema_migrations(version INTEGER,name TEXT,applied_at TEXT);
          PRAGMA user_version=3;
        ''')
        con.commit(); con.close()
        with self.assertRaises(PulseDatabaseError):
            restore_database(lookalike, target)
        self.assertEqual(target.read_bytes(), before)

    def test_failed_restore_stage_leaves_live_database_untouched(self):
        target = self.root / 'active.db'
        with get_connection(target) as con:
            add_subject(con, 'Active')
        before = target.read_bytes()
        backup_v2 = self.root / 'backup-v2.db'
        create_v2_database(backup_v2)
        with patch('pulsecli.database._migration_3', side_effect=RuntimeError('stage failure')):
            with self.assertRaises(PulseDatabaseError):
                restore_database(backup_v2, target)
        self.assertEqual(target.read_bytes(), before)

    def test_invalid_unversioned_lookalike_is_not_mistaken_for_pulse(self):
        db = self.root / 'impostor.db'
        con = sqlite3.connect(db)
        con.executescript('CREATE TABLE subjects(id INTEGER,name TEXT); CREATE TABLE attendance(id INTEGER,subject_id INTEGER); CREATE TABLE study_sessions(id INTEGER,topic TEXT);')
        con.commit(); con.close()
        before = db.read_bytes()
        with self.assertRaises(PulseDatabaseError):
            with get_connection(db):
                pass
        self.assertEqual(db.read_bytes(), before)

    def test_simultaneous_initializers_are_serialized_and_idempotent(self):
        db = self.root / 'concurrent.db'
        failures: list[BaseException] = []
        def initialize():
            try:
                with get_connection(db) as con:
                    self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0], 5)
            except BaseException as exc:
                failures.append(exc)
        threads = [threading.Thread(target=initialize) for _ in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=10)
        self.assertTrue(all(not thread.is_alive() for thread in threads), 'initializer thread timed out')
        self.assertEqual(failures, [])
        with get_connection(db) as con:
            self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0], 5)
            self.assertEqual(con.execute('SELECT COUNT(*) FROM schema_migrations').fetchone()[0], 5)


class UnicodeMarkupAndDashboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / 'literal-[bold].db'
        self.runner = CliRunner()

    def tearDown(self):
        self.tmp.cleanup()

    def invoke(self, *args):
        return self.runner.invoke(app, ['--db', str(self.db), *args])

    def test_unicode_subject_matching_and_safe_rename_preserve_foreign_keys(self):
        with get_connection(self.db) as con:
            subject_id = create_subject(con, 'Électro')
            attendance_id = log_attendance(con, 'électro', 'attended')
            with self.assertRaises(ValueError):
                create_subject(con, 'électro')
            rename_subject(con, subject_id, 'Electronics')
            self.assertEqual(log_attendance(con, 'ELECTRONICS', 'skipped', session_number=2), 2)
            self.assertEqual(con.execute('SELECT subject_id FROM attendance WHERE id=?', (attendance_id,)).fetchone()[0], subject_id)
            self.assertEqual(subject_name_collisions(con), [])

    def test_migration_detects_unicode_normalization_collisions_without_merging(self):
        db = self.root / 'unicode-v2.db'
        create_v2_database(db, add_data=False)
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("INSERT INTO subjects(name) VALUES ('Électro')")
            con.execute("INSERT INTO subjects(name) VALUES ('électro')")
        with get_connection(db) as con:
            collisions = subject_name_collisions(con)
            self.assertEqual(len(collisions), 1)
            ids = [int(x) for x in str(collisions[0]['ids']).split(',')]
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                log_attendance(con, 'ÉLECTRO', 'attended')
            rename_subject(con, ids[1], 'Electronics')
            self.assertEqual(len(subject_name_collisions(con)), 0)
            self.assertEqual(con.execute('SELECT COUNT(*) FROM subjects').fetchone()[0], 2)

    def test_markup_like_user_values_remain_literal_in_mutations_history_stats(self):
        subject = '[/bold] [bold]Electrical ☃'
        result = self.invoke('subject', 'add', subject)
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke('attendance', 'log', subject, ' ATTENDED ', '--note', '[/green] [bold]note[/bold]')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn('Attended', result.stdout)
        result = self.invoke('attendance', 'history')
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke('study', 'log', '[/bold] [bold]Python ☃', '1')
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke('study', 'report')
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke('stats')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertNotIn('MarkupError', result.stdout)
        self.assertIn('[/bold]', result.stdout)

    def test_markup_like_semester_names_and_database_paths_render_literally(self):
        result = self.invoke('init')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn(str(self.db), result.stdout.replace("\n", ""))
        semester_name = '[/bold] [italic]Semester ☃'
        result = self.invoke('semester', 'add', semester_name, '--current')
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke('semester', 'list')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn(semester_name, result.stdout)
        result = self.invoke('subject', 'add', 'Unicode Math', '--semester', semester_name)
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke('subject', 'list')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn(semester_name, result.stdout)
        self.assertNotIn('MarkupError', result.stdout)

    def test_no_data_dashboard_does_not_claim_all_thresholds_met(self):
        self.invoke('subject', 'add', 'Empty Subject')
        result = self.invoke('stats')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn('No valid attendance data to classify', result.stdout)
        self.assertNotIn('None — all records meet', result.stdout)

    def test_exact_dashboard_classification_boundaries_for_all_primary_targets(self):
        for target in range(1,100):
            summary = type('S', (), {'total':100, 'attended':target, 'skipped':100-target})()
            label, _ = classify_attendance(summary, target, target-1)
            self.assertEqual(label, 'ON TRACK', f'target={target}')
            if target > 1:
                below = type('S', (), {'total':100, 'attended':target-1, 'skipped':101-target})()
                below_label, _ = classify_attendance(below, target, target-1)
                self.assertEqual(below_label, 'WATCH', f'target={target}, below boundary')
        for target in (29,57,58):
            summary = type('S', (), {'total':100, 'attended':target, 'skipped':100-target})()
            self.assertEqual(classify_attendance(summary,target,target-1)[0], 'ON TRACK')


class CorrectiveCliAndRestoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / 'm01-r1-cli.db'
        self.runner = CliRunner()

    def tearDown(self):
        self.tmp.cleanup()

    def invoke(self, *args: str):
        return self.runner.invoke(app, ['--db', str(self.db), *args])

    def test_study_history_edit_and_confirmed_delete_cli(self):
        result = self.invoke('study', 'log', '  Python  ', '30')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn('Python', result.stdout)
        result = self.invoke('study', 'history')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn('manual', result.stdout)
        self.assertIn('30', result.stdout)
        result = self.invoke('study', 'edit', '1', '--topic', 'Python [/bold]', '--minutes', '45')
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke('study', 'history')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn('Python [/bold]', result.stdout)
        self.assertIn('45', result.stdout)
        result = self.invoke('study', 'delete', '1', '--yes')
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke('study', 'history')
        self.assertIn('No study sessions logged', result.stdout)

    def test_study_cli_rejects_future_and_invalid_dates(self):
        result = self.invoke('study', 'log', 'Math', '15', '--date', (date.today() + timedelta(days=1)).isoformat())
        self.assertEqual(result.exit_code, 1, result.stdout)
        self.assertIn('future', result.stdout.lower())
        result = self.invoke('study', 'log', 'Math', '15', '--date', '2026-02-30')
        self.assertEqual(result.exit_code, 1, result.stdout)
        self.assertNotIn('Traceback', result.stdout)

    def test_attendance_cli_prints_normalized_status_used_for_persistence(self):
        self.invoke('subject', 'add', 'Math')
        result = self.invoke('attendance', 'log', 'Math', ' ATTENDED ')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn('Logged: Attended', result.stdout)
        self.assertNotIn('Logged: Skipped', result.stdout)
        result = self.invoke('attendance', 'history')
        self.assertIn('ATTENDED', result.stdout)

    def test_attendance_report_lists_invalid_date_and_legacy_identity_ids_for_correction(self):
        self.invoke('subject', 'add', 'Mathematics')
        result = self.invoke('attendance', 'log', 'Mathematics', 'attended')
        self.assertEqual(result.exit_code, 0, result.stdout)
        with get_connection(self.db) as con:
            con.execute("UPDATE attendance SET occurred_on='2026-02-30',session_number=NULL WHERE id=1")
        result = self.invoke('attendance', 'report')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn('Attendance records needing date review: #1', result.stdout)
        self.assertIn('Legacy session identity unresolved: #1', result.stdout)
        result = self.invoke('attendance', 'edit', '1', '--date', date.today().isoformat())
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke('attendance', 'reconcile', '1', '--session', '1')
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke('attendance', 'report')
        self.assertNotIn('Attendance records needing date review:', result.stdout)
        self.assertNotIn('Legacy session identity unresolved:', result.stdout)

    def test_future_legacy_study_record_can_be_reviewed_and_corrected(self):
        with get_connection(self.db) as con:
            record_id = log_manual_session(con, 'Physics', 20)
            future = (date.today() + timedelta(days=2)).isoformat()
            con.execute("UPDATE study_sessions SET session_date=?, entry_method='legacy' WHERE id=?", (future, record_id))
        result = self.invoke('study', 'report')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn('future-dated record', result.stdout)
        result = self.invoke('study', 'history')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn('Physics', result.stdout)
        result = self.invoke('study', 'delete', str(record_id), '--yes')
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke('study', 'report')
        self.assertNotIn('Study data review:', result.stdout)

    def test_invalid_study_legacy_record_can_be_deleted_after_history_review(self):
        with get_connection(self.db) as con:
            record_id = log_manual_session(con, 'Physics', 20)
            con.execute("UPDATE study_sessions SET session_date=?, entry_method='legacy' WHERE id=?", ('2026-02-30', record_id))
        result = self.invoke('study', 'history')
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn('2026-02-30', result.stdout)
        result = self.invoke('study', 'delete', str(record_id), '--yes')
        self.assertEqual(result.exit_code, 0, result.stdout)

    def test_restore_rejects_v3_database_missing_session_unique_index(self):
        valid = self.root / 'valid.db'
        with get_connection(valid):
            pass
        invalid = self.root / 'missing-index.db'
        backup_database(valid, invalid)
        con = sqlite3.connect(invalid)
        con.execute('DROP INDEX idx_attendance_session_unique')
        con.commit(); con.close()
        with get_connection(self.db) as active:
            active.execute("INSERT INTO app_settings(setting_key,setting_value) VALUES ('sentinel','keep')")
        with self.assertRaises(PulseDatabaseError):
            restore_database(invalid, self.db)
        with get_connection(self.db) as active:
            sentinel = active.execute("SELECT setting_value FROM app_settings WHERE setting_key='sentinel'").fetchone()[0]
        self.assertEqual(sentinel, 'keep')

    def test_restore_rejects_invalid_application_settings_without_touching_active_db(self):
        invalid = self.root / 'invalid-settings.db'
        with get_connection(invalid) as con:
            con.execute("UPDATE app_settings SET setting_value='not-a-number' WHERE setting_key='attendance_primary_target'")
        with get_connection(self.db) as con:
            con.execute("INSERT INTO app_settings(setting_key,setting_value) VALUES ('sentinel','active')")
        with self.assertRaises(PulseDatabaseError):
            restore_database(invalid, self.db)
        with get_connection(self.db) as con:
            self.assertEqual(con.execute("SELECT setting_value FROM app_settings WHERE setting_key='sentinel'").fetchone()[0], 'active')

    def test_restore_rejects_invalid_legacy_record_fields_without_touching_active_db(self):
        invalid = self.root / 'invalid-record.db'
        with get_connection(invalid) as con:
            sid = add_subject(con, 'Chemistry')
            con.execute('PRAGMA ignore_check_constraints=ON')
            con.execute("INSERT INTO attendance(subject_id,kind,status,occurred_on,note,session_number) VALUES (?,?,?,?,?,?)",
                        (sid, 'class', 'present-ish', date.today().isoformat(), 'invalid', 1))
        with get_connection(self.db) as con:
            con.execute("INSERT INTO app_settings(setting_key,setting_value) VALUES ('sentinel','active')")
        with self.assertRaises(PulseDatabaseError):
            restore_database(invalid, self.db)
        with get_connection(self.db) as con:
            self.assertEqual(con.execute("SELECT setting_value FROM app_settings WHERE setting_key='sentinel'").fetchone()[0], 'active')

    def test_restore_aborts_on_concurrent_lock_failure_even_after_safety_copy(self):
        import pulsecli.database as database_module
        source = self.root / 'source-lock.db'
        with get_connection(source):
            pass
        with get_connection(self.db) as con:
            con.execute("INSERT INTO app_settings(setting_key,setting_value) VALUES ('sentinel','active')")
        before = self.db.read_bytes()
        real_connect = database_module._connect
        def fail_destination_lock(path):
            if Path(path).resolve() == self.db.resolve():
                raise sqlite3.OperationalError('database is locked')
            return real_connect(path)
        with patch('pulsecli.database._connect', side_effect=fail_destination_lock):
            with self.assertRaisesRegex(PulseDatabaseError, 'exclusive restore lock'):
                restore_database(source, self.db)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertTrue(list(self.root.glob('m01-r1-cli.pre-restore-*.db')))

    def test_restore_refuses_live_sqlite_sidecar_without_replacing_active_db(self):
        source = self.root / 'source.db'
        with get_connection(source):
            pass
        with get_connection(self.db) as con:
            con.execute("INSERT INTO app_settings(setting_key,setting_value) VALUES ('sentinel','active')")
        sidecar = self.db.with_name(self.db.name + '-journal')
        sidecar.write_text('active journal marker', encoding='utf-8')
        with self.assertRaisesRegex(PulseDatabaseError, 'exclusive access'):
            restore_database(source, self.db)
        with get_connection(self.db) as con:
            self.assertEqual(con.execute("SELECT setting_value FROM app_settings WHERE setting_key='sentinel'").fetchone()[0], 'active')

    def test_random_database_bytes_fail_readonly_inspection_cleanly(self):
        self.db.write_bytes(b'not a SQLite database')
        with self.assertRaises(PulseDatabaseError):
            with get_readonly_connection(self.db):
                pass


if __name__ == '__main__':
    unittest.main()
