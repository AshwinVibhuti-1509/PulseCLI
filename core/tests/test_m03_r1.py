"""Focused M03-R1 regression coverage for findings P-039 through P-042."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from typer.testing import CliRunner

from pulsecli.analytics import _period_aggregates, _period_bounds, build_analytics, validate_date_range
from pulsecli.cli import app
from pulsecli.database import (
    PulseDatabaseError,
    _migration_1,
    _migration_3,
    _migration_4,
    MIGRATION_NAMES,
    _validate_database_file,
    get_connection,
    restore_database,
)
from pulsecli.export import publish_bytes_atomically, serialize_json_export, build_csv_bundle
from pulsecli.portable_backup import (
    DATABASE_MEMBER,
    MANIFEST_MEMBER,
    create_portable_backup,
    inspect_portable_backup,
    restore_portable_backup,
)
from tests.test_m03 import M03Fixture
from tests.test_m01_r1 import create_v2_database


def _rewrite_portable(source: Path, destination: Path, mutate) -> Path:
    with zipfile.ZipFile(source, "r") as original:
        manifest = json.loads(original.read(MANIFEST_MEMBER))
        database = original.read(DATABASE_MEMBER)
    mutate(manifest)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MANIFEST_MEMBER, json.dumps(manifest, ensure_ascii=False, sort_keys=True))
        archive.writestr(DATABASE_MEMBER, database)
    return destination


class PublicationSafetyR1Tests(M03Fixture):
    def _second_pulse_database(self, name: str) -> Path:
        path = self.root / name
        with get_connection(path):
            pass
        return path

    def _cli(self, *args: str):
        return CliRunner().invoke(app, ["--db", str(self.db), *args])

    def test_cli_json_export_cannot_replace_another_academic_database(self):
        other = self._second_pulse_database("other-academic.sqlite3")
        before = hashlib.sha256(other.read_bytes()).hexdigest()
        result = self._cli("export", "json", str(other), "--semester", "M03 Semester", "--overwrite")
        self.assertNotEqual(result.exit_code, 0, result.stdout)
        self.assertIn("SQLite database", result.stdout)
        self.assertEqual(hashlib.sha256(other.read_bytes()).hexdigest(), before)
        self.assertEqual(_validate_database_file(other), 5)

    def test_cli_csv_export_cannot_replace_another_academic_database(self):
        other = self._second_pulse_database("other-academic.csv")
        before = other.read_bytes()
        result = self._cli("export", "csv", str(other), "--semester", "M03 Semester", "--overwrite")
        self.assertNotEqual(result.exit_code, 0, result.stdout)
        self.assertEqual(other.read_bytes(), before)
        self.assertEqual(_validate_database_file(other), 5)

    def test_portable_backup_cannot_replace_sqlite_disguised_as_pulsebackup(self):
        other = self._second_pulse_database("masquerading.pulsebackup")
        before = hashlib.sha256(other.read_bytes()).hexdigest()
        with self.assertRaises(PulseDatabaseError):
            create_portable_backup(self.db, other, overwrite=True)
        self.assertEqual(hashlib.sha256(other.read_bytes()).hexdigest(), before)
        self.assertEqual(_validate_database_file(other), 5)

    def test_non_pulsecli_sqlite_database_is_protected_by_content(self):
        other = self.root / "unrelated-export.json"
        connection = sqlite3.connect(other)
        try:
            connection.execute("CREATE TABLE private_data (value TEXT)")
            connection.execute("INSERT INTO private_data VALUES ('preserve')")
            connection.commit()
        finally:
            connection.close()
        before = other.read_bytes()
        with self.assertRaises(PulseDatabaseError):
            publish_bytes_atomically(b'{"replacement":true}', other, self.db, overwrite=True)
        self.assertEqual(other.read_bytes(), before)
        check = sqlite3.connect(other)
        try:
            self.assertEqual(check.execute("SELECT value FROM private_data").fetchone()[0], "preserve")
        finally:
            check.close()

    def test_destination_path_lock_blocks_cooperating_process_publication(self):
        destination = self.root / "cooperating-output.json"
        script = (
            "import sys\n"
            "from pathlib import Path\n"
            "from pulsecli.database import _database_operation_lock\n"
            "with _database_operation_lock(Path(sys.argv[1])):\n"
            "    print('READY', flush=True)\n"
            "    sys.stdin.readline()\n"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", script, str(destination)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, cwd=str(Path(__file__).resolve().parents[1]),
        )
        try:
            self.assertEqual(process.stdout.readline().strip(), "READY")
            with mock.patch("pulsecli.database._LOCK_TIMEOUT_SECONDS", 0.05):
                with self.assertRaisesRegex(PulseDatabaseError, "busy"):
                    publish_bytes_atomically(b"new", destination, self.db, overwrite=True)
            self.assertFalse(destination.exists())
        finally:
            if process.stdin is not None:
                process.stdin.write("release\n")
                process.stdin.flush()
                process.stdin.close()
            process.wait(timeout=5)
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
        self.assertEqual(process.returncode, 0)

    def test_nested_same_thread_publication_against_live_database_is_rejected(self):
        other = self._second_pulse_database("live-target.db")
        with get_connection(other):
            with self.assertRaisesRegex(PulseDatabaseError, "live database connection"):
                publish_bytes_atomically(b"replace", other, self.db, overwrite=True)
        self.assertEqual(_validate_database_file(other), 5)

    def test_symbolic_link_hard_link_and_reserved_destinations_are_rejected(self):
        ordinary = self.root / "ordinary.txt"
        ordinary.write_text("keep", encoding="utf-8")
        symlink = self.root / "symlink.txt"
        try:
            symlink.symlink_to(ordinary)
        except (OSError, NotImplementedError):
            symlink = None
        if symlink is not None:
            with self.assertRaises(PulseDatabaseError):
                publish_bytes_atomically(b"x", symlink, self.db, overwrite=True)
        hardlink = self.root / "hardlink.txt"
        try:
            os.link(ordinary, hardlink)
        except OSError as exc:
            self.skipTest(f"Filesystem does not support hard links: {exc}")
        with self.assertRaises(PulseDatabaseError):
            publish_bytes_atomically(b"x", hardlink, self.db, overwrite=True)
        with self.assertRaises(PulseDatabaseError):
            publish_bytes_atomically(b"x", Path(str(self.db) + "-wal"), self.db, overwrite=True)
        self.assertEqual(ordinary.read_text(encoding="utf-8"), "keep")

    def test_ordinary_export_destination_can_be_overwritten(self):
        destination = self.root / "ordinary.json"
        destination.write_text("old", encoding="utf-8")
        result = publish_bytes_atomically(b'{"new":true}\n', destination, self.db, overwrite=True)
        self.assertEqual(result.resolve(strict=True), destination.resolve(strict=True))
        self.assertEqual(destination.read_bytes(), b'{"new":true}\n')

    def test_failed_atomic_publication_preserves_existing_destination(self):
        destination = self.root / "stable.json"
        destination.write_bytes(b"original bytes")
        before = destination.read_bytes()
        with mock.patch("pulsecli.export.os.replace", side_effect=OSError("injected replace failure")):
            with self.assertRaises(PulseDatabaseError):
                publish_bytes_atomically(b"replacement", destination, self.db, overwrite=True)
        self.assertEqual(destination.read_bytes(), before)
        self.assertEqual(list(self.root.glob(".stable.json.*.tmp")), [])

    def test_publication_does_not_change_source_database_fingerprint(self):
        before = self.fingerprint()
        destination = self.root / "fingerprint.json"
        publish_bytes_atomically(b"{}", destination, self.db)
        self.assertEqual(self.fingerprint(), before)


class PortableValidationR1Tests(M03Fixture):
    def _rewrite(self, package: Path, name: str, mutate) -> Path:
        return _rewrite_portable(package, self.root / name, mutate)

    def test_wrong_static_table_counts_rejected_by_inspect_preview_and_restore(self):
        package = self.make_portable_package()
        malformed = self._rewrite(package, "wrong-counts.pulsebackup", lambda m: m["table_counts"].update(attendance=999))
        with self.assertRaisesRegex(ValueError, "table_counts"):
            inspect_portable_backup(malformed)
        cli_result = self._cli_preview(malformed)
        self.assertNotEqual(cli_result.exit_code, 0, cli_result.stdout)
        with self.assertRaisesRegex(ValueError, "table_counts"):
            restore_portable_backup(malformed, self.root / "new-target.db", confirm=True)

    def _cli_preview(self, package: Path):
        # A real restore-preview CLI call uses the same shared staging path.
        result = CliRunner().invoke(app, ["--db", str(self.db), "portable-backup", "restore-preview", str(package)])
        self.assertNotEqual(result.exit_code, 0, result.stdout)
        return result

    def test_wrong_counts_leave_existing_restore_destination_unchanged(self):
        package = self.make_portable_package()
        malformed = self._rewrite(package, "wrong-counts-restore.pulsebackup", lambda m: m["table_counts"].update(subjects=100))
        destination = self.root / "existing-target.db"
        with get_connection(destination):
            pass
        before = hashlib.sha256(destination.read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            restore_portable_backup(malformed, destination, confirm=True)
        self.assertEqual(hashlib.sha256(destination.read_bytes()).hexdigest(), before)

    def test_optional_table_counts_and_stale_quality_counts_are_informational(self):
        package = self.make_portable_package()
        without_counts = self._rewrite(
            package, "no-counts.pulsebackup", lambda m: m.pop("table_counts", None)
        )
        self.assertTrue(inspect_portable_backup(without_counts)["valid"])
        stale_quality = self._rewrite(
            package, "stale-quality.pulsebackup",
            lambda m: m["data_quality_counts"].update({"attendance.future_ids": 999}),
        )
        result = inspect_portable_backup(stale_quality)
        self.assertTrue(result["valid"])
        self.assertFalse(result["manifest_data_quality_counts_match"])

    def test_valid_matching_static_table_counts_are_accepted(self):
        result = inspect_portable_backup(self.make_portable_package())
        self.assertTrue(result["valid"])
        self.assertIn("attendance", result["table_counts"])

    def test_package_changed_after_preview_is_revalidated_during_restore(self):
        package = self.make_portable_package()
        self.assertTrue(inspect_portable_backup(package)["valid"])
        changed = self._rewrite(
            package, "changed-after-preview.pulsebackup",
            lambda m: m["table_counts"].update(subjects=m["table_counts"]["subjects"] + 1),
        )
        destination = self.root / "post-preview-target.db"
        with get_connection(destination):
            pass
        before = hashlib.sha256(destination.read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            restore_portable_backup(changed, destination, confirm=True)
        self.assertEqual(hashlib.sha256(destination.read_bytes()).hexdigest(), before)

    def test_schema_zero_manifest_rejects_boolean_negative_and_fractional_versions(self):
        package = self.make_portable_package()
        invalid_values = (True, False, -1, 0.5, "0")
        for index, invalid in enumerate(invalid_values):
            malformed = self._rewrite(
                package, f"invalid-schema-type-{index}.pulsebackup",
                lambda manifest, value=invalid: manifest.update(schema_version=value),
            )
            with self.subTest(schema_version=invalid):
                with self.assertRaises(ValueError):
                    inspect_portable_backup(malformed)

    def test_actual_legacy_schema_zero_database_can_be_portably_recovered(self):
        legacy = self.root / "genuine-v0.db"
        connection = sqlite3.connect(legacy)
        try:
            _migration_1(connection)
            connection.execute("INSERT INTO subjects(id,name) VALUES (7,'Legacy Mathematics')")
            connection.execute(
                "INSERT INTO attendance(id,subject_id,kind,status,occurred_on,note) VALUES (88,7,'class','attended','2026-11-25','v0 record')"
            )
            connection.execute(
                "INSERT INTO study_sessions(id,topic,duration_seconds,started_at,ended_at,session_date) VALUES (55,'Legacy Algebra',1800,'2026-11-25T10:00:00','2026-11-25T10:30:00','2026-11-25')"
            )
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(_validate_database_file(legacy), 0)
        source_fingerprint = hashlib.sha256(legacy.read_bytes()).hexdigest()
        package = self.root / "legacy-v0.pulsebackup"
        create_portable_backup(legacy, package)
        package_fingerprint = hashlib.sha256(package.read_bytes()).hexdigest()
        inspected = inspect_portable_backup(package)
        self.assertEqual(inspected["source_schema_version"], 0)
        self.assertEqual(inspected["resulting_schema_version"], 5)
        destination = self.root / "restored-v0.db"
        restore_portable_backup(package, destination, confirm=True)
        self.assertEqual(_validate_database_file(destination), 5)
        restored = sqlite3.connect(destination)
        try:
            self.assertEqual(restored.execute("SELECT id,name FROM subjects WHERE id=7").fetchone(), (7, "Legacy Mathematics"))
            self.assertEqual(restored.execute("SELECT id,subject_id,note FROM attendance WHERE id=88").fetchone(), (88, 7, "v0 record"))
            self.assertEqual(restored.execute("SELECT id,topic,duration_seconds FROM study_sessions WHERE id=55").fetchone(), (55, "Legacy Algebra", 1800))
        finally:
            restored.close()
        self.assertEqual(hashlib.sha256(legacy.read_bytes()).hexdigest(), source_fingerprint)
        self.assertEqual(hashlib.sha256(package.read_bytes()).hexdigest(), package_fingerprint)

    def test_portable_recovery_supports_schema_versions_two_through_five(self):
        sources: dict[int, Path] = {}
        schema2 = self.root / "schema-v2.db"
        create_v2_database(schema2)
        sources[2] = schema2

        schema3 = self.root / "schema-v3.db"
        create_v2_database(schema3)
        connection = sqlite3.connect(schema3)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("BEGIN")
            _migration_3(connection)
            connection.execute("INSERT INTO schema_migrations(version,name) VALUES (3,?)", (MIGRATION_NAMES[3],))
            connection.execute("PRAGMA user_version=3")
            connection.commit()
        finally:
            connection.close()
        sources[3] = schema3

        schema4 = self.root / "schema-v4.db"
        create_v2_database(schema4)
        connection = sqlite3.connect(schema4)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("BEGIN")
            _migration_3(connection)
            connection.execute("INSERT INTO schema_migrations(version,name) VALUES (3,?)", (MIGRATION_NAMES[3],))
            connection.execute("PRAGMA user_version=3")
            _migration_4(connection)
            connection.execute("INSERT INTO schema_migrations(version,name) VALUES (4,?)", (MIGRATION_NAMES[4],))
            connection.execute("PRAGMA user_version=4")
            connection.commit()
        finally:
            connection.close()
        sources[4] = schema4
        sources[5] = self.db

        for version, source in sources.items():
            with self.subTest(source_schema=version):
                self.assertEqual(_validate_database_file(source), version)
                source_before = hashlib.sha256(source.read_bytes()).hexdigest()
                package = self.root / f"schema-v{version}.pulsebackup"
                create_portable_backup(source, package)
                preview = inspect_portable_backup(package)
                self.assertEqual(preview["source_schema_version"], version)
                self.assertEqual(preview["resulting_schema_version"], 5)
                destination = self.root / f"restored-v{version}.db"
                restore_portable_backup(package, destination, confirm=True)
                self.assertEqual(_validate_database_file(destination), 5)
                self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_before)
                check = sqlite3.connect(destination)
                try:
                    if version < 5:
                        row = check.execute("SELECT id,name FROM subjects WHERE id=17").fetchone()
                        self.assertEqual(row, (17, "Électro"))
                        self.assertEqual(check.execute("SELECT id,note FROM attendance WHERE id=73").fetchone(), (73, "legacy entry"))
                    else:
                        self.assertGreaterEqual(check.execute("SELECT COUNT(*) FROM subjects").fetchone()[0], 2)
                finally:
                    check.close()

    def test_uninitialized_or_arbitrary_schema_zero_database_is_rejected(self):
        empty = self.root / "empty-v0.db"
        sqlite3.connect(empty).close()
        with self.assertRaises(PulseDatabaseError):
            create_portable_backup(empty, self.root / "empty-v0.pulsebackup")
        arbitrary = self.root / "arbitrary-v0.db"
        connection = sqlite3.connect(arbitrary)
        try:
            connection.execute("CREATE TABLE random_table (value TEXT)")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(PulseDatabaseError):
            create_portable_backup(arbitrary, self.root / "arbitrary-v0.pulsebackup")


class AnalyticsPeriodR1Tests(M03Fixture):
    def test_implicit_semester_range_obeys_maximum_inclusive_days(self):
        with self.assertRaisesRegex(ValueError, "3660"):
            validate_date_range(None, None, semester_start="2000-01-01", semester_end="2020-01-01")
        first = date(2000, 1, 1)
        last = first + timedelta(days=3659)
        self.assertEqual(validate_date_range(None, None, semester_start=first.isoformat(), semester_end=last.isoformat()), (first, last))

    def test_explicit_exact_maximum_and_invalid_maximum_days(self):
        first = date(2000, 1, 1)
        last = first + timedelta(days=3659)
        self.assertEqual(validate_date_range(first, last), (first, last))
        for invalid in (True, False, 0, -1, 1.5, "3660"):
            with self.assertRaises(ValueError):
                validate_date_range(first, first, maximum_days=invalid)
        with self.assertRaises(ValueError):
            validate_date_range(first, last + timedelta(days=1))

    def test_period_boundaries_near_calendar_minimum_and_maximum_do_not_overflow(self):
        self.assertTrue(_period_bounds(date.min, date.min + timedelta(days=2), "weekly"))
        self.assertTrue(_period_bounds(date.max - timedelta(days=2), date.max, "weekly"))
        self.assertTrue(_period_bounds(date(9999, 12, 30), date.max, "monthly"))
        self.assertTrue(_period_bounds(date.max, date.max, "daily"))

    def test_out_of_window_exclusions_do_not_enter_shared_week_or_month_buckets(self):
        first = date(2026, 12, 2)
        last = date(2026, 12, 6)
        attendance = [
            {"id": 1, "occurred_on": "2026-12-01", "trust_state": "excluded", "status": "attended"},
            {"id": 2, "occurred_on": "2026-12-07", "trust_state": "excluded", "status": "skipped"},
            {"id": 3, "occurred_on": "2026-12-03", "trust_state": "excluded", "status": "attended"},
            {"id": 4, "occurred_on": "20261204", "trust_state": "excluded", "status": "attended"},
        ]
        study = [
            {"id": 11, "session_date": "2026-12-01", "trust_state": "excluded", "duration_seconds": 10},
            {"id": 12, "session_date": "2026-12-03", "trust_state": "excluded", "duration_seconds": 20},
            {"id": 13, "session_date": "20261204", "trust_state": "excluded", "duration_seconds": 30},
        ]
        periods = _period_aggregates(attendance, study, first, last, as_of=date(2026, 12, 4))
        self.assertEqual([row["excluded_attendance_records"] for row in periods["weekly"]], [1])
        self.assertEqual([row["excluded_study_records"] for row in periods["weekly"]], [1])
        self.assertEqual([row["excluded_attendance_records"] for row in periods["monthly"]], [1])
        self.assertEqual([row["excluded_study_records"] for row in periods["monthly"]], [1])

    def test_global_data_quality_retains_out_of_window_and_unplaceable_record_ids(self):
        first, last = date(2026, 12, 2), date(2026, 12, 6)
        snapshot = {
            "attendance": [
                {"id": 1, "subject_id": 1, "kind": "class", "status": "attended", "occurred_on": "2026-12-01", "trust_state": "excluded", "quality_reason_codes": ["unresolved_attendance_identity"]},
                {"id": 2, "subject_id": 1, "kind": "class", "status": "attended", "occurred_on": "2026-12-07", "trust_state": "excluded", "quality_reason_codes": ["unresolved_attendance_identity"]},
                {"id": 3, "subject_id": 1, "kind": "class", "status": "attended", "occurred_on": "20261204", "trust_state": "excluded", "quality_reason_codes": ["invalid_calendar_date"]},
                {"id": 4, "subject_id": 1, "kind": "class", "status": "attended", "occurred_on": "2026-12-03", "trust_state": "excluded", "quality_reason_codes": ["unresolved_attendance_identity"]},
            ],
            "subjects": [{"id": 1, "name": "Mathematics", "code": None}],
            "study_sessions": [
                {"id": 11, "session_date": "2026-12-01", "trust_state": "excluded", "quality_reason_codes": ["invalid_or_unverifiable_study_record"]},
                {"id": 12, "session_date": "20261204", "trust_state": "excluded", "quality_reason_codes": ["invalid_calendar_date"]},
            ],
            "semester": {"id": 1, "name": "Sem", "starts_on": "2026-09-01", "ends_on": "2027-01-31"},
            "as_of": "2026-12-04", "attendance_targets": {"primary": 85, "secondary": 75},
            "schedule_quality": {}, "scheduled_sessions": [], "scope": {},
        }
        report = build_analytics(snapshot, date_from=first, date_through=last)
        quality = report["data_quality"]
        self.assertEqual(quality["attendance_excluded_outside_requested_range_ids"], [1, 2])
        self.assertEqual(quality["attendance_unplaceable_date_ids"], [3])
        self.assertEqual(quality["study_excluded_outside_requested_range_ids"], [11])
        self.assertEqual(quality["study_unplaceable_date_ids"], [12])
        self.assertEqual(report["trends"]["weekly"][0]["excluded_attendance_records"], 1)

    def test_current_week_and_month_have_distinct_incomplete_observation_flags(self):
        as_of = date(2026, 12, 4)
        weekly = _period_aggregates([], [], date(2026, 11, 30), date(2026, 12, 6), as_of=as_of)["weekly"][0]
        monthly = _period_aggregates([], [], date(2026, 12, 1), date(2026, 12, 31), as_of=as_of)["monthly"][0]
        self.assertTrue(weekly["current"])
        self.assertFalse(weekly["partial"])
        self.assertTrue(weekly["incomplete_observation"])
        self.assertEqual(weekly["observation_status"], "in_progress")
        self.assertTrue(monthly["current"])
        self.assertFalse(monthly["partial"])
        self.assertTrue(monthly["incomplete_observation"])
        past_window = _period_aggregates([], [], date(2026, 11, 30), date(2026, 12, 2), as_of=as_of)["weekly"][0]
        self.assertFalse(past_window["current"])
        self.assertFalse(past_window["incomplete_observation"])

    def test_historical_complete_partial_and_future_period_statuses(self):
        as_of = date(2026, 12, 4)
        periods = _period_aggregates([], [], date(2026, 11, 15), date(2027, 2, 10), as_of=as_of)["monthly"]
        by_key = {item["key"]: item for item in periods}
        self.assertEqual(by_key["2026-10"]["observation_status"] if "2026-10" in by_key else by_key["2026-11"]["observation_status"], "complete")
        self.assertEqual(by_key["2027-01"]["observation_status"], "future")
        self.assertFalse(by_key["2026-11"]["incomplete_observation"])
        self.assertTrue(by_key["2026-11"]["partial"])
        self.assertTrue(by_key["2027-02"]["partial"])

    def test_cli_weekly_report_labels_current_observation_as_incomplete(self):
        as_of = self.today
        monday = as_of - timedelta(days=as_of.weekday())
        sunday = monday + timedelta(days=6)
        result = CliRunner().invoke(
            app,
            ["--db", str(self.db), "analytics", "weekly", "--semester", "M03 Semester",
             "--from", monday.isoformat(), "--through", sunday.isoformat()],
        )
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("Observation", result.stdout)
        self.assertIn("In Progress", result.stdout)
        self.assertIn("incomplete", result.stdout)

    def test_json_csv_and_cli_expose_consistent_current_period_semantics(self):
        from pulsecli.export import build_json_export, _analytics_csv_rows
        as_of = date(2026, 12, 4)
        snapshot = {
            "attendance": [], "subjects": [], "study_sessions": [],
            "semester": {"id": 1, "name": "Sem", "starts_on": "2026-09-01", "ends_on": "2027-01-31"},
            "as_of": as_of.isoformat(), "attendance_targets": {"primary": 85, "secondary": 75},
            "schedule_quality": {}, "scheduled_sessions": [], "scope": {}, "generated_at": "2026-12-04T12:00:00Z",
        }
        report = build_analytics(snapshot, date_from=date(2026, 11, 30), date_through=date(2026, 12, 6))
        bucket = report["trends"]["weekly"][0]
        self.assertTrue(bucket["incomplete_observation"])
        json_document = build_json_export(snapshot, report)
        self.assertEqual(json_document["analytics"]["trends"]["weekly"][0]["observation_status"], "in_progress")
        csv_rows = _analytics_csv_rows(report)
        row = next(item for item in csv_rows if item["period_grain"] == "weekly")
        self.assertEqual(row["observation_status"], "in_progress")
        self.assertTrue(row["incomplete_observation"])


if __name__ == "__main__":
    unittest.main()
