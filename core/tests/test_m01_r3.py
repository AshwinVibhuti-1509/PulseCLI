"""PULSE-M01-R3 scoped integrity regression tests."""
from __future__ import annotations

import errno
import os
import queue
import sqlite3
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pulsecli.database as database
from pulsecli.attendance import add_subject, log_attendance, summarize_attendance
from pulsecli.dashboard import classify_attendance
from pulsecli.database import PulseDatabaseError, backup_database, get_connection, restore_database, _validate_database_file


class M01R3BackupCoordinationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.source = self.base / "source.db"
        self.dest = self.base / "dest.db"
        for path, subject in ((self.source, "Source"), (self.dest, "Destination")):
            with get_connection(path) as con:
                add_subject(con, subject)

    def tearDown(self):
        self.tmp.cleanup()

    def names(self, path):
        with get_connection(path) as con:
            return [r[0] for r in con.execute("SELECT name FROM subjects ORDER BY name")]

    def test_destination_live_in_same_thread_cannot_be_replaced(self):
        with get_connection(self.dest):
            with self.assertRaisesRegex(PulseDatabaseError, "live connection"):
                backup_database(self.source, self.dest, overwrite=True)
        self.assertEqual(self.names(self.dest), ["Destination"])

    def test_destination_locked_by_cooperating_process_is_preserved(self):
        import os, subprocess, sys
        code = (
            "from pulsecli.database import get_connection; import sys; "
            "ctx = get_connection(sys.argv[1]); con = ctx.__enter__(); "
            "print('READY', flush=True); sys.stdin.readline(); ctx.__exit__(None,None,None)"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1]) + os.pathsep + env.get("PYTHONPATH", "")
        child = subprocess.Popen([sys.executable, "-c", code, str(self.dest)],
                                 cwd=str(Path(__file__).resolve().parents[1]), env=env, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        ready: queue.Queue[str] = queue.Queue()
        stdout_lines: list[str] = []
        stderr_lines: list[str] = []

        def drain_stdout() -> None:
            first = True
            for line in child.stdout:
                stdout_lines.append(line)
                if first:
                    ready.put(line)
                    first = False
            if first:
                ready.put("")

        def drain_stderr() -> None:
            for line in child.stderr:
                stderr_lines.append(line)

        stdout_reader = threading.Thread(target=drain_stdout, daemon=True)
        stderr_reader = threading.Thread(target=drain_stderr, daemon=True)
        stdout_reader.start()
        stderr_reader.start()
        try:
            # The parent waits for a bounded READY event rather than performing
            # an unbounded blocking readline() on the subprocess pipe.
            self.assertEqual(ready.get(timeout=3).strip(), "READY")
            old_timeout = database._LOCK_TIMEOUT_SECONDS
            database._LOCK_TIMEOUT_SECONDS = 0.15
            try:
                with self.assertRaises(PulseDatabaseError):
                    backup_database(self.source, self.dest, overwrite=True)
            finally:
                database._LOCK_TIMEOUT_SECONDS = old_timeout
        finally:
            # Signal release, close stdin, wait/reap with bounded terminate/kill
            # fallbacks, drain output, and close all three Popen stream wrappers.
            try:
                if child.stdin and not child.stdin.closed:
                    try:
                        child.stdin.write("release\n")
                        child.stdin.flush()
                    except (BrokenPipeError, OSError, ValueError):
                        pass
                    child.stdin.close()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
            finally:
                stdout_reader.join(timeout=3)
                stderr_reader.join(timeout=3)
                for stream in (child.stdin, child.stdout, child.stderr):
                    if stream is not None and not stream.closed:
                        stream.close()
        self.assertEqual(child.returncode, 0, "".join(stderr_lines))
        self.assertEqual(self.names(self.dest), ["Destination"])

    def test_destination_locked_by_another_thread_is_preserved(self):
        ready = threading.Event()
        release = threading.Event()
        def holder():
            with get_connection(self.dest):
                ready.set()
                release.wait(3)
        thread = threading.Thread(target=holder)
        thread.start()
        self.assertTrue(ready.wait(2))
        old_timeout = database._LOCK_TIMEOUT_SECONDS
        database._LOCK_TIMEOUT_SECONDS = 0.15
        try:
            with self.assertRaises(PulseDatabaseError):
                backup_database(self.source, self.dest, overwrite=True)
        finally:
            database._LOCK_TIMEOUT_SECONDS = old_timeout
            release.set()
            thread.join(3)
        self.assertEqual(self.names(self.dest), ["Destination"])

    def test_source_destination_alias_is_rejected(self):
        alias = self.base / "source-link.db"
        # Probe only the OS operation. Keep backup and its assertion outside.
        try:
            alias.symlink_to(self.source)
        except OSError as exc:
            privilege = os.name == "nt" and getattr(exc, "winerror", None) == 1314
            if privilege or exc.errno in {errno.ENOSYS, errno.EOPNOTSUPP}:
                self.skipTest(f"Cannot create a symbolic link on this host: {exc}")
            raise
        self.assertTrue(alias.is_symlink())
        self.assertTrue(alias.samefile(self.source))
        with self.assertRaises(PulseDatabaseError):
            backup_database(self.source, alias, overwrite=True)

    def test_relative_and_absolute_alias_is_rejected(self):
        with self.assertRaises(PulseDatabaseError):
            backup_database(self.source, self.base / "." / "source.db", overwrite=True)

    def test_opposite_direction_backups_complete_without_deadlock(self):
        errors = []
        barrier = threading.Barrier(2)
        def run(a, b):
            try:
                barrier.wait()
                backup_database(a, b, overwrite=True)
            except Exception as exc:
                errors.append(exc)
        # Use ordinary inactive backup files rather than the live source DBs.
        a, b = self.base / "a.db", self.base / "b.db"
        with get_connection(a) as c: add_subject(c, "A")
        with get_connection(b) as c: add_subject(c, "B")
        # Both requests acquire {a,b} in the same canonical order.
        t1=threading.Thread(target=run,args=(a,b))
        t2=threading.Thread(target=run,args=(b,a))
        t1.start();t2.start();t1.join(3);t2.join(3)
        self.assertFalse(t1.is_alive() or t2.is_alive())
        self.assertEqual(errors, [])

    def test_normal_backup_and_restore_round_trip(self):
        backup = self.base / "backup.db"
        backup_database(self.source, backup)
        restore_database(backup, self.dest)
        self.assertEqual(self.names(self.dest), ["Source"])


class M01R3SchemaLiteralTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.base=Path(self.tmp.name)
        self.db=self.base/"valid.db"
        with get_connection(self.db): pass

    def tearDown(self): self.tmp.cleanup()

    def mutate(self, replacement):
        conn=sqlite3.connect(self.db)
        conn.execute("PRAGMA writable_schema=ON")
        sql=conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='attendance'").fetchone()[0]
        conn.execute("UPDATE sqlite_master SET sql=? WHERE type='table' AND name='attendance'",(replacement(sql),))
        conn.execute("PRAGMA writable_schema=OFF")
        conn.commit();conn.close()

    def test_changed_check_literal_case_is_rejected(self):
        self.mutate(lambda sql: sql.replace("'class'", "'CLASS'"))
        with self.assertRaises(PulseDatabaseError): _validate_database_file(self.db)

    def test_changed_check_literal_whitespace_is_rejected(self):
        self.mutate(lambda sql: sql.replace("'class'", "'class '"))
        with self.assertRaises(PulseDatabaseError): _validate_database_file(self.db)

    def test_changed_default_literal_is_rejected(self):
        self.mutate(lambda sql: sql.replace("DEFAULT ''", "DEFAULT 'x'"))
        with self.assertRaises(PulseDatabaseError): _validate_database_file(self.db)

    def test_changed_quoted_identifier_is_rejected(self):
        self.mutate(lambda sql: sql.replace("occurred_on", '"occurred_on"'))
        with self.assertRaises(PulseDatabaseError): _validate_database_file(self.db)

    def test_active_database_unchanged_when_bad_backup_rejected(self):
        backup=self.base/"bad.db"
        with get_connection(backup): pass
        c=sqlite3.connect(backup); c.execute("PRAGMA writable_schema=ON")
        sql=c.execute("SELECT sql FROM sqlite_master WHERE name='attendance'").fetchone()[0]
        c.execute("UPDATE sqlite_master SET sql=? WHERE name='attendance'",(sql.replace("'class'","'CLASS'"),))
        c.execute("PRAGMA writable_schema=OFF");c.commit();c.close()
        with self.assertRaises(PulseDatabaseError): restore_database(backup,self.db)
        with get_connection(self.db) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0],5)


class M01R3AttendanceQualityTests(unittest.TestCase):
    def test_future_invalid_record_forces_review_without_contaminating_trusted_total(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"a.db"
            with get_connection(path) as con:
                sid=add_subject(con,"Math")
                log_attendance(con,"Math","attended")
                con.execute("INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES(?,?,?,?,?)",
                            (sid,"class","skipped",(date.today()+timedelta(days=1)).isoformat(),"legacy future"))
                summary=summarize_attendance(con,sid,"class")
                self.assertEqual((summary.total,summary.attended,summary.skipped),(1,1,0))
                self.assertEqual(summary.invalid_records,1)
                self.assertEqual(summary.unresolved_records,0)
                self.assertEqual(classify_attendance(summary)[0],"DATA REVIEW")

    def test_malformed_unresolved_record_is_not_double_counted_as_unresolved(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"a.db"
            with get_connection(path) as con:
                sid=add_subject(con,"Math")
                con.execute("INSERT INTO attendance(subject_id,kind,status,occurred_on,note) VALUES(?,?,?,?,?)",
                            (sid,"lab","attended","not-a-date","legacy"))
                summary=summarize_attendance(con,sid,"lab")
                self.assertEqual(summary.invalid_records,1)
                self.assertEqual(summary.unresolved_records,0)
                self.assertEqual(classify_attendance(summary)[0],"DATA REVIEW")


class M01R3StudyValidationTests(unittest.TestCase):
    def test_database_backup_rejects_inconsistent_new_timer_record(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"a.db"
            with get_connection(path) as con:
                con.execute("""INSERT INTO study_sessions(topic,topic_key,duration_seconds,started_at,ended_at,
                    session_date,entry_method) VALUES(?,?,?,?,?,?,?)""",
                    ("Python","python",1,"2026-11-26T10:00:00","2026-11-26T10:10:00",
                     date.today().isoformat(),"timer"))
            with self.assertRaisesRegex(PulseDatabaseError,"invalid newly recorded study"):
                _validate_database_file(path)

    def test_valid_elapsed_tolerance_boundary_is_accepted(self):
        from pulsecli.study_validation import measured_study_row_valid
        end = datetime.now().replace(microsecond=0) - timedelta(seconds=10)
        start = end - timedelta(seconds=62)
        row = {"session_date": start.date().isoformat(), "duration_seconds": 60,
               "topic": "Python", "entry_method": "timer",
               "started_at": start.isoformat(), "ended_at": end.isoformat(),
               "keys": lambda: ["session_date","duration_seconds","topic","entry_method","started_at","ended_at"]}
        self.assertTrue(measured_study_row_valid(row))

    def test_mismatched_session_date_is_rejected(self):
        from pulsecli.study_validation import measured_study_row_valid
        yesterday = date.today() - timedelta(days=1)
        start = datetime.combine(date.today(), datetime.min.time()).replace(hour=9)
        row = {"session_date": yesterday.isoformat(), "duration_seconds": 60, "topic": "Python",
               "entry_method": "timer", "started_at": start.isoformat(),
               "ended_at": (start+timedelta(seconds=60)).isoformat(),
               "keys": lambda: ["session_date","duration_seconds","topic","entry_method","started_at","ended_at"]}
        self.assertFalse(measured_study_row_valid(row))

    def test_timezone_aware_elapsed_duration_is_checked_as_absolute_time(self):
        from pulsecli.study_validation import measured_study_row_valid
        now = datetime.now(timezone.utc).replace(microsecond=0)
        start = now - timedelta(minutes=10)
        row = {"session_date": start.astimezone().date().isoformat(), "duration_seconds": 60, "topic": "Python",
               "entry_method": "timer", "started_at": start.isoformat(),
               "ended_at": now.isoformat(),
               "keys": lambda: ["session_date","duration_seconds","topic","entry_method","started_at","ended_at"]}
        self.assertFalse(measured_study_row_valid(row))

    def test_invalid_legacy_study_record_is_quarantined_not_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"legacy.db"
            with get_connection(path) as con:
                con.execute("""INSERT INTO study_sessions(topic,topic_key,duration_seconds,started_at,ended_at,
                    session_date,entry_method) VALUES(?,?,?,?,?,?,?)""",
                    ("Legacy","legacy",1,"2026-11-26T10:00:00","2026-11-26T10:10:00",
                     date.today().isoformat(),"legacy"))
            self.assertEqual(_validate_database_file(path),5)

    def test_manual_record_is_valid_without_fabricated_clock_times(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"a.db"
            with get_connection(path) as con:
                con.execute("""INSERT INTO study_sessions(topic,topic_key,duration_seconds,started_at,ended_at,
                    session_date,entry_method) VALUES(?,?,?,?,?,?,?)""",
                    ("Math","math",60,None,None,date.today().isoformat(),"manual"))
            self.assertEqual(_validate_database_file(path),5)


class M01FinalAttendanceDateGateTests(unittest.TestCase):
    def _make_db(self, path: Path, *, row_date: str | None = None, session_number: int | None = 1):
        with get_connection(path) as con:
            sid = add_subject(con, "Calendar Validation")
            if row_date is not None:
                con.execute(
                    "INSERT INTO attendance(subject_id,kind,status,occurred_on,note,session_number) "
                    "VALUES(?,?,?,?,?,?)",
                    (sid, "class", "attended", row_date, "fixture", session_number),
                )
        return sid

    def test_python_date_parser_rejects_invalid_leap_year_boundaries(self):
        from pulsecli.attendance_dates import parse_canonical_attendance_date
        self.assertEqual(parse_canonical_attendance_date("2024-02-29", allow_future=True), date(2024, 2, 29))
        self.assertEqual(parse_canonical_attendance_date("2000-02-29", allow_future=True), date(2000, 2, 29))
        for value in ("2023-02-29", "1900-02-29", "2024-02-30", "2024-04-31"):
            with self.subTest(value=value):
                self.assertIsNone(parse_canonical_attendance_date(value, allow_future=True))

    def test_noncanonical_attendance_date_representations_are_rejected(self):
        from pulsecli.attendance_dates import parse_canonical_attendance_date
        for value in ("20240229", "2024-2-09", "2024-W09-4", " 2024-02-29", "2024-02-29 ", None, 20240229):
            with self.subTest(value=value):
                self.assertIsNone(parse_canonical_attendance_date(value, allow_future=True))

    def test_resolved_impossible_calendar_date_is_rejected_by_database_validation(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "impossible.db"
            self._make_db(db, row_date="2024-02-30")
            with self.assertRaisesRegex(PulseDatabaseError, "resolved attendance record.*invalid"):
                _validate_database_file(db)

    def test_invalid_resolved_record_blocks_backup_creation(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            source, backup = base / "invalid.db", base / "backup.db"
            self._make_db(source, row_date="2024-02-30")
            with self.assertRaisesRegex(PulseDatabaseError, "resolved attendance record"):
                backup_database(source, backup)
            self.assertFalse(backup.exists())

    def test_invalid_resolved_backup_is_rejected_without_changing_active_database(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            active, backup = base / "active.db", base / "bad-backup.db"
            self._make_db(active, row_date=date.today().isoformat())
            self._make_db(backup, row_date="2024-02-30")
            with self.assertRaisesRegex(PulseDatabaseError, "resolved attendance record"):
                restore_database(backup, active)
            with get_connection(active) as con:
                rows = con.execute("SELECT occurred_on,session_number FROM attendance").fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["occurred_on"], date.today().isoformat())
                self.assertEqual(rows[0]["session_number"], 1)

    def test_future_resolved_record_is_rejected_at_recovery_boundary(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "future.db"
            self._make_db(db, row_date=(date.today() + timedelta(days=1)).isoformat())
            with self.assertRaisesRegex(PulseDatabaseError, "resolved attendance record"):
                _validate_database_file(db)

    def test_valid_historical_unresolved_record_remains_backup_and_restore_eligible(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            source, backup, destination = base / "source.db", base / "backup.db", base / "destination.db"
            self._make_db(source, row_date="2024-02-29", session_number=None)
            with get_connection(destination):
                pass
            backup_database(source, backup)
            restore_database(backup, destination)
            with get_connection(destination) as con:
                row = con.execute("SELECT occurred_on,session_number,note FROM attendance").fetchone()
                self.assertEqual((row["occurred_on"], row["session_number"], row["note"]),
                                 ("2024-02-29", None, "fixture"))

    def test_dashboard_suppresses_all_clear_for_invalid_resolved_date(self):
        from io import StringIO
        from rich.console import Console
        from pulsecli.dashboard import build_weekly_stats, render_dashboard
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "dashboard-invalid.db"
            self._make_db(path, row_date="2024-02-30")
            with get_connection(path) as con:
                stats = build_weekly_stats(con, today=date.today())
                output = StringIO()
                render_dashboard(Console(file=output, force_terminal=False, color_system=None), stats)
            rendered = output.getvalue()
            self.assertIn("DATA REVIEW", rendered)
            self.assertNotIn("Attendance warnings  None", rendered)
            self.assertIn("malformed date record(s)", rendered)

    def test_dashboard_suppresses_all_clear_for_unresolved_historical_record(self):
        from io import StringIO
        from rich.console import Console
        from pulsecli.dashboard import build_weekly_stats, render_dashboard
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "dashboard-unresolved.db"
            self._make_db(path, row_date="2024-02-29", session_number=None)
            with get_connection(path) as con:
                stats = build_weekly_stats(con, today=date.today())
                output = StringIO()
                render_dashboard(Console(file=output, force_terminal=False, color_system=None), stats)
            rendered = output.getvalue()
            self.assertNotIn("Attendance warnings  None", rendered)
            self.assertIn("unresolved legacy session identity", rendered)


class M01FinalHardLinkGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.source = self.base / "source.db"
        self.destination = self.base / "destination.db"
        with get_connection(self.source) as con:
            add_subject(con, "Replacement Source")
        with get_connection(self.destination) as con:
            add_subject(con, "Original Destination")

    def tearDown(self):
        self.tmp.cleanup()

    def make_hard_link(self, source: Path, alias: Path):
        import errno
        try:
            import os
            os.link(source, alias)
        except (AttributeError, NotImplementedError) as exc:
            self.skipTest(f"Hard links are not supported by this platform: {exc}")
        except OSError as exc:
            unsupported = {getattr(errno, "ENOSYS", -1), getattr(errno, "EOPNOTSUPP", -1),
                           getattr(errno, "ENOTSUP", -1), getattr(errno, "EPERM", -1)}
            if exc.errno in unsupported:
                self.skipTest(f"Hard-link creation is unsupported by this filesystem/platform: {exc}")
            raise

    def test_connection_rejects_a_database_with_multiple_hard_links(self):
        alias = self.base / "database-alias.db"
        self.make_hard_link(self.source, alias)
        with self.assertRaisesRegex(PulseDatabaseError, "hard links"):
            with get_connection(alias):
                pass

    def test_backup_rejects_replacement_through_hard_link_while_original_is_open(self):
        alias = self.base / "destination-alias.db"
        with get_connection(self.destination) as live:
            self.make_hard_link(self.destination, alias)
            with self.assertRaisesRegex(PulseDatabaseError, "hard links"):
                backup_database(self.source, alias, overwrite=True)
            names = [r[0] for r in live.execute("SELECT name FROM subjects ORDER BY name")]
            self.assertEqual(names, ["Original Destination"])
        self.assertTrue(self.destination.samefile(alias))
        alias.unlink()
        with get_connection(self.destination) as con:
            self.assertEqual(con.execute("SELECT name FROM subjects").fetchone()[0], "Original Destination")

    def test_restore_rejects_hard_linked_destination(self):
        alias = self.base / "restore-destination-alias.db"
        backup = self.base / "valid-backup.db"
        backup_database(self.source, backup)
        self.make_hard_link(self.destination, alias)
        with self.assertRaisesRegex(PulseDatabaseError, "hard links"):
            restore_database(backup, self.destination)
        alias.unlink()
        with get_connection(self.destination) as con:
            self.assertEqual(con.execute("SELECT name FROM subjects").fetchone()[0], "Original Destination")

    def test_backup_and_restore_refuse_reserved_lock_and_sqlite_sidecar_destinations(self):
        backup = self.base / "valid-backup.db"
        backup_database(self.source, backup)
        for suffix in (".pulsecli.lock", ".PULSECLI.LOCK", "-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                destination = self.base / f"unsafe{suffix}"
                with self.assertRaisesRegex(PulseDatabaseError, "reserved destination"):
                    backup_database(self.source, destination)
                with self.assertRaisesRegex(PulseDatabaseError, "reserved destination"):
                    restore_database(backup, destination)
                self.assertFalse(destination.exists())
