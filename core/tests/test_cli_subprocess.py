"""Real installed-wheel subprocess acceptance for the released CLI surface."""
from __future__ import annotations

import csv
import hashlib
import io
from contextlib import closing
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from pulsecli.academics import add_semester
from pulsecli.attendance import add_subject, log_attendance
from pulsecli.database import (
    MIGRATION_NAMES, _connect, _migration_1, _migration_2, _migration_3, _migration_4,
    _validate_database_file,
)
from pulsecli.portable_backup import create_portable_backup
from scripts.smoke_support import install


class InstalledWheelCliTests(unittest.TestCase):
    """Build/install the wheel offline, then invoke its entry point outside source."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repo = Path(__file__).resolve().parents[1]
        cls.area_obj = tempfile.TemporaryDirectory(prefix="pulse-m04-installed-wheel-")
        cls.addClassCleanup(cls.area_obj.cleanup)
        cls.area = Path(cls.area_obj.name)
        artifact = os.environ.get("PULSECLI_TEST_WHEEL")
        if artifact:
            cls.wheel = Path(artifact).resolve(strict=True)
        else:
            cls.wheel = cls.build_wheel()

        cls.python, cls.pulse = install(cls.wheel, cls.area)
        cls.import_location = subprocess.run(
            [str(cls.python), "-c", "import pathlib,pulsecli; print(pathlib.Path(pulsecli.__file__).resolve())"],
            cwd=cls.area, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        if cls.import_location.returncode != 0:
            raise RuntimeError(f"Installed import failed: {cls.import_location.stderr}")
        cls.import_path = Path(cls.import_location.stdout.strip())
        if cls.repo in cls.import_path.parents:
            raise RuntimeError(f"CLI imported from the source tree instead of the installed wheel: {cls.import_path}")

    @classmethod
    def build_wheel(cls):
        cls.build_source = cls.area / "wheel build source"
        cls.build_source.mkdir()
        for filename in ("pyproject.toml", "README.md", "LICENSE"):
            shutil.copy2(cls.repo / filename, cls.build_source / filename)
        shutil.copytree(cls.repo / "pulsecli", cls.build_source / "pulsecli",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        wheel_dir = cls.area / "wheel output"
        wheel_dir.mkdir()
        build = subprocess.run(
            [sys.executable, "-m", "pip", "wheel", "--disable-pip-version-check",
             "--no-index", "--no-deps", "--no-build-isolation", "--wheel-dir", str(wheel_dir),
             str(cls.build_source)],
            cwd=cls.area, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
        if build.returncode != 0:
            raise RuntimeError(f"Offline wheel build failed. stdout:\n{build.stdout}\nstderr:\n{build.stderr}")
        wheels = list(wheel_dir.glob("pulsecli-1.4.0rc1-*.whl"))
        if len(wheels) != 1:
            raise RuntimeError(f"Expected exactly one target wheel, found: {wheels}")
        return wheels[0]

    def setUp(self) -> None:
        self.temp_obj = tempfile.TemporaryDirectory(prefix="PulseCLI M04 Ω case ")
        self.root = Path(self.temp_obj.name)
        self.cwd = self.root / "working directory Ω"
        self.cwd.mkdir()
        self.home = self.root / "temporary home"
        self.home.mkdir()
        self.db = self.root / "College records Ω.db"
        self.env = os.environ.copy()
        self.env.pop("PYTHONPATH", None)
        self.env["PYTHONUTF8"] = "1"
        self.env["HOME"] = str(self.home)
        self.env["USERPROFILE"] = str(self.home)
        self.env.pop("NO_COLOR", None)
        self.env.pop("PYTHONOPTIMIZE", None)
        self.env["PYTHONWARNINGS"] = "default"
        self.env["PULSECLI_DB"] = str(self.db)

    def tearDown(self) -> None:
        self.temp_obj.cleanup()

    def run_cli(self, *args: str, db: Path | None = None, expect: int = 0,
                timeout: int = 25, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = self.env.copy()
        env["PULSECLI_DB"] = str(db or self.db)
        if extra_env:
            env.update(extra_env)
        result = subprocess.run(
            [str(self.pulse), *map(str, args)], cwd=self.cwd, env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        self.assertEqual(
            result.returncode, expect,
            f"Command: {args!r}\nexit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        return result

    @staticmethod
    def fingerprint(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    @staticmethod
    def rows(path: Path, sql: str) -> list[tuple[object, ...]]:
        with closing(sqlite3.connect(path)) as connection:
            return connection.execute(sql).fetchall()

    def create_academic_fixture(self) -> tuple[date, int, int]:
        selected = date.today()
        starts = selected.isoformat()
        ends = (selected + timedelta(days=35)).isoformat()
        self.run_cli("init")
        with closing(sqlite3.connect(self.db)) as connection, connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM semesters").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM subjects").fetchone()[0], 0)
        self.run_cli("semester", "add", "M04 Semester Ω", "--start-date", starts,
                     "--end-date", ends, "--current")
        self.run_cli("subject", "add", "Mathematics Ω", "--code", "MAT404", "--semester", "M04 Semester Ω")
        self.run_cli("timetable", "rule", "add", "Mathematics Ω", "--weekday", str(selected.isoweekday()),
                     "--start", "09:00", "--end", "10:00", "--semester", "M04 Semester Ω",
                     "--active-from", starts, "--active-through", ends, "--room", "Lab Ω")
        self.run_cli("timetable", "generate", "--semester", "M04 Semester Ω")
        self.run_cli("timetable", "calendar", "--month", selected.strftime("%Y-%m"),
                     "--semester", "M04 Semester Ω")
        pending_before = self.fingerprint(self.db)
        today = self.run_cli("today", "--date", starts)
        self.assertIn("PENDING", today.stdout)
        self.assertIn("not treated as skipped", " ".join(today.stdout.split()))
        self.assertEqual(self.fingerprint(self.db), pending_before)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 0)
            occurrence = connection.execute(
                "SELECT id FROM scheduled_sessions WHERE scheduled_on=? AND subject_id=(SELECT id FROM subjects WHERE name=?)",
                (starts, "Mathematics Ω"),
            ).fetchone()
        self.assertIsNotNone(occurrence, "generation did not create the requested date's occurrence")
        return selected, int(occurrence[0]), int(self.rows(self.db, "SELECT id FROM subjects WHERE name='Mathematics Ω'")[0][0])

    def test_narrow_pending_then_explicit_attendance_preserves_both_ids(self):
        selected, occurrence, _ = self.create_academic_fixture()

        def narrow():
            before = self.fingerprint(self.db)
            result = self.run_cli("today", "--date", selected.isoformat(), extra_env={"COLUMNS": "40"})
            self.assertEqual(before, self.fingerprint(self.db))
            text = " ".join(result.stdout.split())
            self.assertIn("Mathematics Ω", text)
            self.assertIn(f"Occurrence #{occurrence} ", text)
            self.assertNotIn("SKIPPED", text)
            return text

        self.assertIn("PENDING", narrow())
        self.assertEqual(self.rows(self.db, "SELECT id FROM attendance"), [])
        self.run_cli("attendance", "log", "Mathematics Ω", "attended", "--date",
                     selected.isoformat(), "--scheduled-session", str(occurrence))
        [(record, link)] = self.rows(self.db, "SELECT id,scheduled_session_id FROM attendance")
        self.assertEqual(link, occurrence)
        attended = narrow()
        self.assertIn(f"ATTENDED (attendance #{record})", attended)
        self.assertNotIn("PENDING", attended)
        before = self.fingerprint(self.db)
        self.run_cli("export", "json", str(self.db), "--semester", "M04 Semester Ω", "--overwrite", expect=2)
        self.assertEqual(before, self.fingerprint(self.db))

    def test_installed_wheel_first_run_timetable_today_and_explicit_attendance_workflow(self) -> None:
        selected, occurrence_id, subject_id = self.create_academic_fixture()
        linked = self.run_cli("attendance", "log", "Mathematics Ω", "attended", "--date",
                              selected.isoformat(), "--scheduled-session", str(occurrence_id),
                              "--note", "=SUM(A1:A2)")
        self.assertIn("record ID", linked.stdout)
        self.assertIn(f"occurrence #{occurrence_id}", linked.stdout)
        record_id = int(linked.stdout.split("record ID ", 1)[1].split()[0])

        history = self.run_cli("attendance", "history")
        self.assertIn(str(record_id), history.stdout)
        self.assertIn("attended", history.stdout.lower())
        today_before = self.fingerprint(self.db)
        today = self.run_cli("today", "--semester", "M04 Semester Ω", "--date", selected.isoformat())
        normalized_today = " ".join(today.stdout.split())
        self.assertIn("ATTENDED", normalized_today)
        self.assertIn(f"attendance #{record_id}", normalized_today)
        self.assertIn("1 attended / 0 skipped (1 total)", normalized_today)
        self.assertEqual(self.fingerprint(self.db), today_before)

        report = self.run_cli("attendance", "report")
        self.assertIn("1/1", report.stdout.replace(" ", ""))
        dashboard = self.run_cli("stats", "--days", "7")
        self.assertIn("Mathematics", dashboard.stdout)
        forecast_before = self.fingerprint(self.db)
        forecast = self.run_cli("forecast")
        self.assertIn("Forecast", forecast.stdout)
        scenario = self.run_cli("forecast", "scenario", "Mathematics Ω", "--attend", "1", "--skip", "0",
                                "--semester", "M04 Semester Ω")
        self.assertIn("hypothetical", scenario.stdout.lower())
        complete_scenario = self.run_cli(
            "forecast", "scenario", "Mathematics Ω", "--attend", "5", "--skip", "0",
            "--semester", "M04 Semester Ω",
        )
        self.assertIn("FULL REMAINING SCENARIO", complete_scenario.stdout)
        complete_text = " ".join(complete_scenario.stdout.lower().split())
        self.assertIn("unmodeled scheduled sessions excluded from this scenario: 0", complete_text)
        invalid_scenario = self.run_cli(
            "forecast", "scenario", "Mathematics Ω", "--attend", "6", "--skip", "0",
            "--semester", "M04 Semester Ω", expect=1,
        )
        self.assertTrue(invalid_scenario.stdout or invalid_scenario.stderr)
        self.assertEqual(self.fingerprint(self.db), forecast_before)

        subject_analytics = self.run_cli("analytics", "subject", "Mathematics Ω", "--semester", "M04 Semester Ω")
        weekly = self.run_cli("analytics", "weekly", "--semester", "M04 Semester Ω")
        monthly = self.run_cli("analytics", "monthly", "--semester", "M04 Semester Ω")
        semester_analytics = self.run_cli("analytics", "semester", "M04 Semester Ω")
        self.assertIn("Overall", subject_analytics.stdout)
        self.assertIn("100.00%", subject_analytics.stdout)
        self.assertIn("Weekly history", weekly.stdout)
        self.assertIn("Monthly history", monthly.stdout)
        self.assertIn("Overall", semester_analytics.stdout)

        study = self.run_cli("study", "log", "Algorithms Ω", "45", "--date", selected.isoformat())
        self.assertIn("Logged 45 minute(s)", study.stdout)
        study_id = int(self.rows(self.db, "SELECT id FROM study_sessions WHERE topic='Algorithms Ω'")[0][0])
        corrected_study = self.run_cli(
            "study", "edit", str(study_id), "--topic", "Algorithms and data structures Ω", "--minutes", "50"
        )
        self.assertIn(f"#{study_id}", corrected_study.stdout)
        study_history = self.run_cli("study", "history")
        study_report = self.run_cli("study", "report", "--days", "7")
        self.assertIn("Algorithms", study_history.stdout)
        self.assertIn("Algorithms", study_report.stdout)
        self.assertIn("50", study_history.stdout)
        self.assertEqual(
            self.rows(self.db, "SELECT topic,duration_seconds FROM study_sessions WHERE id=?".replace("?", str(study_id))),
            [("Algorithms and data structures Ω", 3000)],
        )
        study_analytics = self.run_cli("analytics", "semester", "M04 Semester Ω")
        self.assertIn("Manual estimate", study_analytics.stdout)

        # CSV is formula-safe for spreadsheet consumers; JSON preserves source text.
        csv_bundle = self.root / "analytics export Ω.zip"
        json_export = self.root / "analytics export Ω.json"
        export_fingerprint = self.fingerprint(self.db)
        self.run_cli("export", "csv", str(csv_bundle), "--semester", "M04 Semester Ω", "--include-notes")
        self.run_cli("export", "json", str(json_export), "--semester", "M04 Semester Ω", "--include-notes")
        self.assertEqual(self.fingerprint(self.db), export_fingerprint)
        with zipfile.ZipFile(csv_bundle) as archive:
            self.assertEqual(set(archive.namelist()), {
                "manifest.json", "attendance.csv", "study_sessions.csv", "subjects.csv",
                "semesters.csv", "scheduled_sessions.csv", "analytics.csv",
            })
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["format"], "pulsecli.analytics-csv")
            attendance_text = archive.read("attendance.csv").decode("utf-8")
            self.assertIn("'=SUM(A1:A2)", attendance_text)
        payload = json.loads(json_export.read_text(encoding="utf-8"))
        self.assertEqual(payload["format"], "pulsecli.analytics-export")
        exported = next(item for item in payload["records"]["attendance"] if item["id"] == record_id)
        self.assertEqual(exported["note"], "=SUM(A1:A2)")
        self.assertEqual(exported["trust_state"], "trusted")
        self.assertEqual(exported["scheduled_session_id"], occurrence_id)
        self.assertEqual(subject_id, exported["subject_id"])

        no_notes_json = self.root / "analytics export private Ω.json"
        self.run_cli("export", "json", str(no_notes_json), "--semester", "M04 Semester Ω")
        no_notes_payload = json.loads(no_notes_json.read_text(encoding="utf-8"))
        no_notes_record = next(item for item in no_notes_payload["records"]["attendance"] if item["id"] == record_id)
        self.assertNotIn("note", no_notes_record)

        no_notes_csv = self.root / "analytics export private Ω.zip"
        self.run_cli("export", "csv", str(no_notes_csv), "--semester", "M04 Semester Ω")
        with zipfile.ZipFile(no_notes_csv) as archive:
            private_manifest = json.loads(archive.read("manifest.json"))
            private_attendance = next(
                csv.DictReader(io.StringIO(archive.read("attendance.csv").decode("utf-8")))
            )
        self.assertFalse(private_manifest["notes_included"])
        self.assertEqual(private_attendance["note"], "")

    def test_installed_wheel_identity_reconciliation_edit_and_exit_code_contract(self) -> None:
        selected, occurrence_id, subject_id = self.create_academic_fixture()
        first = self.run_cli("attendance", "log", "Mathematics Ω", "attended", "--date",
                             selected.isoformat(), "--scheduled-session", str(occurrence_id))
        first_id = int(first.stdout.split("record ID ", 1)[1].split()[0])
        with closing(sqlite3.connect(self.db)) as connection, connection:
            semester_id = connection.execute("SELECT id FROM semesters WHERE name='M04 Semester Ω'").fetchone()[0]
            cursor = connection.execute(
                "INSERT INTO attendance(subject_id,semester_id,kind,status,occurred_on,note,session_number) "
                "VALUES(?,?,?,?,?,?,NULL)",
                (subject_id, semester_id, "class", "skipped", selected.isoformat(), "legacy unverified"),
            )
            unresolved_id = int(cursor.lastrowid)
        before_review = self.run_cli("today", "--date", selected.isoformat())
        self.assertIn(f"#{unresolved_id}", before_review.stdout)
        self.assertIn("UNRESOLVED", before_review.stdout)
        self.run_cli("attendance", "reconcile", str(unresolved_id), "--session", "2")
        corrected = self.run_cli("attendance", "edit", str(unresolved_id), "--status", "attended",
                                 "--note", "verified correction")
        self.assertIn("corrected", corrected.stdout.lower())
        history = self.run_cli("attendance", "history")
        self.assertIn(str(first_id), history.stdout)
        self.assertIn(str(unresolved_id), history.stdout)
        report = self.run_cli("attendance", "report", "Mathematics Ω")
        self.assertIn("2/2", report.stdout.replace(" ", ""))
        self.assertEqual(self.rows(self.db, "SELECT id FROM attendance ORDER BY id"), [(first_id,), (unresolved_id,)])

        # Usage errors stay Click/Typer code 2; invalid domain dates retain code 1.
        self.run_cli("today", "--date", "2026-02-30", expect=1)
        self.run_cli("attendance", "log", "Mathematics Ω", "present", expect=1)
        self.run_cli("attendance", "log", expect=2)
        missing_db = self.root / "missing read-only.db"
        missing = self.run_cli("today", db=missing_db, expect=2)
        self.assertIn("pulse init", missing.stdout + missing.stderr)
        self.assertFalse(missing_db.exists())
        invalid_db = self.root / "invalid schema.db"
        with closing(sqlite3.connect(invalid_db)) as connection, connection:
            connection.execute("PRAGMA user_version=4")
        before = invalid_db.read_bytes()
        unsupported = self.run_cli("today", db=invalid_db, expect=2)
        self.assertIn("canonical released PulseCLI", unsupported.stdout + unsupported.stderr)
        self.assertEqual(invalid_db.read_bytes(), before)

    def test_installed_wheel_backup_restore_and_invalid_package_are_non_destructive(self) -> None:
        selected, occurrence_id, _ = self.create_academic_fixture()
        self.run_cli("attendance", "log", "Mathematics Ω", "attended", "--date", selected.isoformat(),
                     "--scheduled-session", str(occurrence_id))
        source_rows = self.rows(self.db, "SELECT id,subject_id,semester_id,status,scheduled_session_id FROM attendance")
        source_schema = self.rows(self.db, "PRAGMA user_version")

        raw_backup = self.root / "raw backup with spaces.db"
        self.run_cli("backup", str(raw_backup))
        with closing(sqlite3.connect(raw_backup)) as connection, connection:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone(), (5,))
        raw_restored = self.root / "raw restored Ω.db"
        self.run_cli("--db", str(raw_restored), "restore", str(raw_backup), "--yes")
        self.assertEqual(self.rows(raw_restored, "PRAGMA user_version"), source_schema)
        self.assertEqual(self.rows(raw_restored, "SELECT id,subject_id,semester_id,status,scheduled_session_id FROM attendance"), source_rows)

        package = self.root / "portable backup Ω.pulsebackup"
        self.run_cli("portable-backup", "create", str(package))
        inspected = self.run_cli("portable-backup", "inspect", str(package))
        self.assertIn("valid", inspected.stdout.lower())
        preview = self.run_cli("portable-backup", "restore-preview", str(package))
        self.assertIn("valid", preview.stdout.lower())
        portable_restored = self.root / "portable restored Ω.db"
        self.run_cli("--db", str(portable_restored), "portable-backup", "restore", str(package), "--confirm")
        self.assertEqual(self.rows(portable_restored, "PRAGMA user_version"), source_schema)
        self.assertEqual(self.rows(portable_restored, "SELECT id,subject_id,semester_id,status,scheduled_session_id FROM attendance"), source_rows)

        bad_package = self.root / "malformed.pulsebackup"
        bad_package.write_bytes(b"not a PulseCLI package")
        destination = self.root / "must not be created.db"
        failed = self.run_cli("--db", str(destination), "portable-backup", "restore", str(bad_package),
                              "--confirm", expect=2)
        self.assertTrue(failed.stdout or failed.stderr)
        self.assertFalse(destination.exists())


    def make_historical_v4_package(self, database: Path, package: Path) -> int:
        selected = date.today() - timedelta(days=2)
        connection = _connect(database)
        try:
            connection.execute("BEGIN")
            connection.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                "applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            for version, migration in enumerate(
                (_migration_1, _migration_2, _migration_3, _migration_4), start=1
            ):
                migration(connection)
                connection.execute(
                    "INSERT INTO schema_migrations(version,name) VALUES (?,?)",
                    (version, MIGRATION_NAMES[version]),
                )
                connection.execute(f"PRAGMA user_version={version}")
            semester_id = add_semester(
                connection, "Historical v4 Semester", selected - timedelta(days=20),
                selected + timedelta(days=20), True,
            )
            add_subject(connection, "Historical v4 Subject", code="HISTV4", semester_name="Historical v4 Semester")
            attendance_id = log_attendance(
                connection, "Historical v4 Subject", "attended", occurred_on=selected,
                note="retained from schema v4",
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        self.assertEqual(_validate_database_file(database), 4)
        create_portable_backup(database, package)
        return attendance_id

    def make_historical_v0_package(self, database: Path, package: Path) -> None:
        connection = sqlite3.connect(database)
        try:
            _migration_1(connection)
            connection.execute("INSERT INTO subjects(id,name) VALUES (7,'Legacy Mathematics')")
            connection.execute(
                "INSERT INTO attendance(id,subject_id,kind,status,occurred_on,note) "
                "VALUES (88,7,'class','attended','2026-11-25','preserved v0 record')"
            )
            connection.execute(
                "INSERT INTO study_sessions(id,topic,duration_seconds,started_at,ended_at,session_date) "
                "VALUES (55,'Legacy Algebra',1800,'2026-11-25T10:00:00','2026-11-25T10:30:00','2026-11-25')"
            )
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(_validate_database_file(database), 0)
        create_portable_backup(database, package)

    def test_installed_wheel_stages_historical_v4_package_to_schema_v5(self) -> None:
        legacy = self.root / "historical schema v4 Ω.db"
        package = self.root / "historical schema v4 Ω.pulsebackup"
        attendance_id = self.make_historical_v4_package(legacy, package)
        self.assertEqual(self.rows(legacy, "PRAGMA user_version"), [(4,)])
        inspected = self.run_cli("portable-backup", "inspect", str(package))
        self.assertIn("Source schema: 4", inspected.stdout)
        self.assertIn("Migration required: yes", inspected.stdout)
        self.run_cli("portable-backup", "restore-preview", str(package))
        destination = self.root / "v4 installed restore Ω.db"
        self.run_cli("--db", str(destination), "portable-backup", "restore", str(package), "--confirm")
        self.assertEqual(self.rows(destination, "PRAGMA user_version"), [(5,)])
        self.assertEqual(self.rows(destination, "PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(
            self.rows(destination, "SELECT id,note FROM attendance WHERE id=?".replace("?", str(attendance_id))),
            [(attendance_id, "retained from schema v4")],
        )
        self.assertEqual(self.rows(legacy, "PRAGMA user_version"), [(4,)])

    def test_installed_wheel_restores_genuine_historical_schema_v0_package(self) -> None:
        legacy = self.root / "genuine historical schema v0 Ω.db"
        package = self.root / "genuine historical schema v0 Ω.pulsebackup"
        self.make_historical_v0_package(legacy, package)
        inspected = self.run_cli("portable-backup", "inspect", str(package))
        self.assertIn("Source schema: 0", inspected.stdout)
        self.assertIn("Resulting supported schema: 5", inspected.stdout)
        destination = self.root / "v0 installed restore Ω.db"
        self.run_cli("--db", str(destination), "portable-backup", "restore", str(package), "--confirm")
        self.assertEqual(self.rows(destination, "PRAGMA user_version"), [(5,)])
        self.assertEqual(self.rows(destination, "SELECT id,name FROM subjects WHERE id=7"), [(7, "Legacy Mathematics")])
        self.assertEqual(self.rows(destination, "SELECT id,subject_id,note FROM attendance WHERE id=88"),
                         [(88, 7, "preserved v0 record")])
        self.assertEqual(self.rows(destination, "SELECT id,topic,duration_seconds FROM study_sessions WHERE id=55"),
                         [(55, "Legacy Algebra", 1800)])

    def test_installed_wheel_global_presentation_controls_cover_help_and_usage_errors(self) -> None:
        self.create_academic_fixture()
        forced = {"FORCE_COLOR": "1", "TERM": "xterm-256color"}

        def assert_no_ansi(result: subprocess.CompletedProcess[str], label: str) -> str:
            combined = result.stdout + result.stderr
            self.assertNotIn("\x1b[", combined, label)
            return combined

        # Default Rich styling remains available when no opt-out is requested.
        default_help = self.run_cli("--help", extra_env=forced)
        self.assertIn("Academic setup", default_help.stdout)
        default_output = self.run_cli("today", "--date", date.today().isoformat(), extra_env=forced)
        if os.name == "nt":
            # Rich routes redirected Win32 standard handles through native
            # console calls. Capture its ANSI rendering on a non-console stream
            # in the installed interpreter as a separate positive control.
            # The real launcher's help and error checks below still run.
            snippet = """import io, sys
from contextlib import redirect_stdout, redirect_stderr
from pulsecli.cli import app
stream = io.StringIO()
try:
    with redirect_stdout(stream), redirect_stderr(stream):
        app()
finally:
    print(stream.getvalue(), end="")
"""
            for args in (("--help",), ("today", "--date", date.today().isoformat())):
                for flags in ((), ("--no-color",)):
                    result = subprocess.run(
                        [str(self.python), "-c", snippet, *flags, *args],
                        cwd=self.cwd, env=self.env | forced, capture_output=True,
                        text=True, encoding="utf-8", timeout=25,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("Academic setup" if "--help" in args else "PENDING", result.stdout)
                    self.assertEqual("\x1b[" in result.stdout, not flags)
        else:
            self.assertIn("\x1b[", default_help.stdout + default_help.stderr)
            self.assertIn("\x1b[", default_output.stdout + default_output.stderr)

        for args in (
            ("--no-color", "--help"),
            ("--no-color", "today", "--help"),
            ("--no-color", "attendance", "report", "--help"),
        ):
            with self.subTest(args=args):
                assert_no_ansi(self.run_cli(*args, extra_env=forced), str(args))

        no_color_env = forced | {"NO_COLOR": "1"}
        assert_no_ansi(self.run_cli("--help", extra_env=no_color_env), "NO_COLOR root help")
        assert_no_ansi(self.run_cli("today", "--help", extra_env=no_color_env), "NO_COLOR child help")
        assert_no_ansi(self.run_cli("attendance", "report", "--help", extra_env=no_color_env), "NO_COLOR nested help")
        assert_no_ansi(self.run_cli("today", "--date", date.today().isoformat(), extra_env=no_color_env), "NO_COLOR normal output")

        for args in (
            ("--ascii", "--help"),
            ("--ascii", "today", "--help"),
            ("--ascii", "attendance", "report", "--help"),
            ("--ascii", "--no-color", "--help"),
            ("--ascii", "--no-color", "attendance", "report", "--help"),
        ):
            with self.subTest(args=args):
                text = self.run_cli(*args, extra_env=forced).stdout
                self.assertFalse(any(0x2500 <= ord(char) <= 0x257F for char in text), str(args))

        error_cases = (
            (("--ascii", "today", "--bogus"), 2),
            (("--ascii", "attendance", "log"), 2),
            (("--ascii", "command-that-does-not-exist"), 2),
        )
        for args, expected in error_cases:
            with self.subTest(args=args):
                result = self.run_cli(*args, expect=expected, extra_env=forced)
                combined = result.stdout + result.stderr
                self.assertFalse(any(0x2500 <= ord(char) <= 0x257F for char in combined), str(args))

        for args in (
            ("--no-color", "today", "--bogus"),
            ("--no-color", "attendance", "log"),
            ("--no-color", "command-that-does-not-exist"),
            ("--ascii", "--no-color", "today", "--bogus"),
        ):
            with self.subTest(args=args):
                assert_no_ansi(self.run_cli(*args, expect=2, extra_env=forced), str(args))

        # ASCII and color opt-outs must not transliterate user-owned labels.
        preserved = self.run_cli(
            "--ascii", "--no-color", "today", "--date", date.today().isoformat(),
            extra_env=forced | {"NO_COLOR": "1"},
        )
        self.assertIn("Mathematics Ω", preserved.stdout)

    def test_installed_wheel_environment_override_help_ascii_no_color_and_source_isolation(self) -> None:
        self.create_academic_fixture()
        self.assertNotIn(str(self.repo), str(self.import_path))
        help_result = self.run_cli("--help")
        for panel in ("Academic setup", "Daily activity", "Study tracking", "Recovery and maintenance"):
            self.assertIn(panel, help_result.stdout)
        self.run_cli("today", "--help")

        env_db = self.root / "environment selected.db"
        self.run_cli("init", db=env_db)
        override_db = self.root / "--db override.db"
        self.run_cli("--db", str(override_db), "init", db=env_db)
        self.assertTrue(override_db.exists())
        self.assertTrue(env_db.exists())
        with closing(sqlite3.connect(self.db)) as connection, connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 5)

        # Exercise installed code's deterministic timer seam without sleeping.
        timer_db = self.root / "timer test.db"
        timer_env = self.env.copy()
        timer_env["PULSECLI_DB"] = str(timer_db)
        init = subprocess.run([str(self.pulse), "init"], cwd=self.cwd, env=timer_env,
                              capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
        snippet = r'''from datetime import datetime, timedelta
from unittest.mock import patch
from typer.testing import CliRunner
from pulsecli.cli import app
class FixedDateTime(datetime):
    calls = 0
    @classmethod
    def now(cls, tz=None):
        cls.calls += 1
        value = datetime(2026, 12, 1, 10, 0, 0) + timedelta(seconds=60 if cls.calls > 1 else 0)
        return cls.fromisoformat(value.isoformat())
with patch("pulsecli.study.datetime", FixedDateTime), patch("pulsecli.study.run_countdown", return_value=(60, True)):
    result = CliRunner().invoke(app, ["study", "timer", "Installed wheel timer", "--minutes", "1", "--break-minutes", "0"])
print(result.output, end="")
raise SystemExit(result.exit_code)'''
        timer = subprocess.run([str(self.python), "-c", snippet], cwd=self.cwd, env=timer_env,
                               capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(timer.returncode, 0, timer.stdout + timer.stderr)
        self.assertIn("Logged 1m", timer.stdout)

        # ASCII mode remains byte-safe for the non-ASCII data in semester labels.
        self.run_cli("--ascii", "--no-color", "today", "--date", date.today().isoformat(),
                     extra_env={"NO_COLOR": "1"})


if __name__ == "__main__":
    unittest.main()
