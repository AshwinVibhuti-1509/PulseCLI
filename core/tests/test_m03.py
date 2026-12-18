"""PULSE-M03 analytics, exports and portable-backup regression tests."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
import warnings
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from typer.testing import CliRunner

from pulsecli.academics import add_semester
from pulsecli.analytics import build_analytics, validate_date_range, _summary
from pulsecli.analytics_queries import load_analytics_snapshot
from pulsecli.attendance import add_subject, log_attendance
from pulsecli.database import (
    PulseDatabaseError,
    _validate_database_file,
    backup_database,
    get_connection,
    get_readonly_connection,
    restore_database,
    MIGRATION_NAMES,
    _connect,
    _migration_1,
    _migration_2,
    _migration_3,
    _migration_4,
)
from pulsecli.export import (
    CSV_MEMBERS,
    build_csv_bundle,
    build_json_export,
    publish_bytes_atomically,
    serialize_json_export,
    validate_json_export,
)
from pulsecli.portable_backup import (
    DATABASE_MEMBER,
    MANIFEST_MEMBER,
    MAX_DATABASE_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_PACKAGE_BYTES,
    create_portable_backup,
    inspect_portable_backup,
    restore_portable_backup,
)
from pulsecli.study import log_manual_session, save_study_session
from pulsecli.timetable import add_rule, cancel_session, generate_timetable
from pulsecli.cli import app


class M03Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="pulsecli-m03-test-")
        self.root = Path(self.temp.name)
        self.db = self.root / "academic.db"
        self.today = date.today()
        self.start = self.today - timedelta(days=90)
        self.end = self.today + timedelta(days=10)
        with get_connection(self.db) as connection:
            self.semester_id = add_semester(
                connection, "M03 Semester", self.start, self.end, make_current=True
            )
            self.math_id = add_subject(connection, "M03 Mathematics", code="MATH", semester_name="M03 Semester")
            self.physics_id = add_subject(connection, "M03 Physics", code="PHYS", semester_name="M03 Semester")
            generate_timetable(connection, self.semester_id)

    def tearDown(self):
        self.temp.cleanup()

    def read_report(self, *, subject_id=None, kind=None, first=None, last=None, as_of=None):
        with get_readonly_connection(self.db) as connection:
            semester = connection.execute(
                "SELECT starts_on,ends_on FROM semesters WHERE id=?", (self.semester_id,)
            ).fetchone()
            first, last = validate_date_range(
                first, last, semester_start=semester["starts_on"], semester_end=semester["ends_on"]
            )
            snapshot = load_analytics_snapshot(
                connection, self.semester_id, subject_id=subject_id, kind=kind,
                date_from=first, date_through=last,
                as_of=as_of or self.today,
                reference_datetime=datetime.now().astimezone(),
            )
            return snapshot, build_analytics(snapshot, date_from=first, date_through=last)

    def fingerprint(self, path=None):
        return hashlib.sha256(Path(path or self.db).read_bytes()).hexdigest()

    def make_portable_package(self, path=None):
        target = path or self.root / "backup.pulsebackup"
        return create_portable_backup(self.db, target)


class AnalyticsTests(M03Fixture):
    def test_trusted_attendance_and_study_aggregation_are_exact(self):
        day = self.today - timedelta(days=2)
        with get_connection(self.db) as connection:
            log_attendance(connection, "M03 Mathematics", "attended", occurred_on=day)
            log_attendance(connection, "M03 Mathematics", "skipped", occurred_on=day + timedelta(days=1))
            log_attendance(connection, "M03 Mathematics", "attended", kind="lab", occurred_on=day)
            log_manual_session(connection, "Algebra", 30, day)
            log_manual_session(connection, "=SUM(1,1)", 15, day + timedelta(days=1))
        snapshot, report = self.read_report()
        self.assertEqual(report["attendance"]["overall"]["attended"], 2)
        self.assertEqual(report["attendance"]["overall"]["skipped"], 1)
        self.assertEqual(report["attendance"]["overall"]["completed"], 3)
        self.assertAlmostEqual(report["attendance"]["overall"]["attendance_percentage"], 200 / 3)
        self.assertEqual(report["study"]["summary"]["sessions"], 2)
        self.assertEqual(report["study"]["summary"]["manual_estimate_duration_seconds"], 2700)
        self.assertEqual(report["study"]["entry_methods"]["timer"]["sessions"], 0)
        self.assertEqual(report["data_quality"]["state"], "OK")

    def test_invalid_future_and_unknown_semester_rows_are_excluded_with_ids(self):
        today = self.today
        with get_connection(self.db) as connection:
            log_attendance(connection, "M03 Mathematics", "attended", occurred_on=today - timedelta(days=1))
            connection.execute(
                "INSERT INTO attendance(subject_id,semester_id,kind,status,occurred_on,note,session_number) VALUES (?,?,?,?,?,?,?)",
                (self.math_id, self.semester_id, "class", "attended", "2026-02-30", "bad date", 2),
            )
            connection.execute(
                "INSERT INTO attendance(subject_id,semester_id,kind,status,occurred_on,note,session_number) VALUES (?,?,?,?,?,?,?)",
                (self.math_id, self.semester_id, "class", "attended", (today + timedelta(days=1)).isoformat(), "future", 3),
            )
            connection.execute(
                "INSERT INTO attendance(subject_id,semester_id,kind,status,occurred_on,note,session_number) VALUES (?,?,?,?,?,?,?)",
                (self.math_id, None, "class", "attended", (today - timedelta(days=2)).isoformat(), "unknown snapshot", 4),
            )
        snapshot, report = self.read_report()
        self.assertEqual(report["attendance"]["overall"]["attended"], 1)
        self.assertEqual(report["attendance"]["overall"]["completed"], 1)
        reasons_by_id = {item["record_id"]: item["reason_codes"] for item in report["attendance"]["excluded_records"]}
        self.assertIn("invalid_calendar_date", reasons_by_id[2])
        self.assertIn("future_completed_attendance", reasons_by_id[3])
        self.assertIn("unknown_semester_membership", reasons_by_id[4])
        self.assertEqual(report["data_quality"]["state"], "DATA REVIEW")

    def test_historical_semester_snapshot_survives_subject_reassignment(self):
        past = self.today - timedelta(days=3)
        with get_connection(self.db) as connection:
            log_attendance(connection, "M03 Mathematics", "attended", occurred_on=past)
            next_sem = add_semester(
                connection, "Next Semester", self.today + timedelta(days=1), self.today + timedelta(days=60)
            )
            connection.execute("UPDATE subjects SET semester_id=? WHERE id=?", (next_sem, self.math_id))
        _, historical = self.read_report(subject_id=self.math_id)
        self.assertEqual(historical["attendance"]["overall"]["attended"], 1)
        with get_readonly_connection(self.db) as connection:
            next_report_snapshot = load_analytics_snapshot(
                connection, next_sem, subject_id=self.math_id,
                date_from=self.today + timedelta(days=1), date_through=self.today + timedelta(days=60),
                as_of=self.today,
            )
            next_report = build_analytics(
                next_report_snapshot, date_from=self.today + timedelta(days=1),
                date_through=self.today + timedelta(days=60),
            )
        self.assertEqual(next_report["attendance"]["overall"]["completed"], 0)

    def test_subject_and_kind_review_are_scope_specific(self):
        with get_connection(self.db) as connection:
            # An unresolved attendance row affects Mathematics class only.
            connection.execute(
                "INSERT INTO attendance(subject_id,semester_id,kind,status,occurred_on,note,session_number) VALUES (?,?,?,?,?,?,NULL)",
                (self.math_id, self.semester_id, "class", "attended", self.today.isoformat(), "unresolved"),
            )
            log_attendance(connection, "M03 Physics", "attended", kind="lab", occurred_on=self.today)
        _, report = self.read_report()
        self.assertEqual(report["attendance"]["scope_states"]["by_subject"][str(self.math_id)]["class"], "DATA REVIEW")
        self.assertEqual(report["attendance"]["scope_states"]["by_subject"][str(self.physics_id)]["lab"], "OK")
        self.assertEqual(report["attendance"]["scope_states"]["by_kind"]["class"], "DATA REVIEW")
        self.assertEqual(report["attendance"]["scope_states"]["by_kind"]["lab"], "OK")

    def test_historical_unrecorded_class_only_marks_matching_scope(self):
        day = self.today - timedelta(days=2)
        with get_connection(self.db) as connection:
            add_rule(connection, "M03 Mathematics", weekday=day.isoweekday(), starts_at="09:00", ends_at="10:00",
                     active_from=day, active_through=day, kind="class")
            add_rule(connection, "M03 Physics", weekday=day.isoweekday(), starts_at="11:00", ends_at="12:00",
                     active_from=day, active_through=day, kind="lab")
            generate_timetable(connection, self.semester_id)
        _, report = self.read_report()
        self.assertEqual(report["attendance"]["scope_states"]["by_subject"][str(self.math_id)]["class"], "DATA REVIEW")
        self.assertEqual(report["attendance"]["scope_states"]["by_subject"][str(self.physics_id)]["lab"], "DATA REVIEW")
        # Both were intentionally generated as past sessions without outcomes.
        self.assertTrue(report["schedule_quality"]["past_scheduled_without_outcome_ids"])

    def test_no_data_state_when_no_trusted_completed_attendance(self):
        _, report = self.read_report()
        self.assertEqual(report["attendance"]["overall"]["state"], "NO DATA")
        self.assertIsNone(report["attendance"]["overall"]["attendance_percentage"])

    def test_overall_summary_state_includes_schedule_coverage_review(self):
        past = self.today - timedelta(days=2)
        with get_connection(self.db) as connection:
            add_rule(connection, "M03 Mathematics", weekday=past.isoweekday(), starts_at="08:00", ends_at="09:00",
                     active_from=past, active_through=past, kind="class")
            generate_timetable(connection, self.semester_id)
        _, report = self.read_report()
        self.assertEqual(report["attendance"]["state"], "DATA REVIEW")
        self.assertEqual(report["attendance"]["overall"]["state"], "DATA REVIEW")

    def test_dated_semester_uses_calendar_window_for_study_only(self):
        yesterday = self.today - timedelta(days=1)
        with get_connection(self.db) as connection:
            log_manual_session(connection, "General revision", 20, yesterday)
        _, report = self.read_report()
        self.assertEqual(report["study"]["summary"]["sessions"], 1)
        self.assertEqual(report["scope"]["study_attribution"], "semester_calendar_window_only_not_verified_membership")
        self.assertFalse(report["scope"]["study_subject_or_kind_filter_applied"])

    def test_undated_semester_requires_explicit_range_for_study(self):
        with get_connection(self.db) as connection:
            sid = add_semester(connection, "Undated Semester")
            add_subject(connection, "Undated Subject", semester_name="Undated Semester")
        with get_readonly_connection(self.db) as connection:
            snapshot = load_analytics_snapshot(connection, sid, as_of=self.today)
            report = build_analytics(snapshot, date_from=None, date_through=None)
        self.assertFalse(report["study"]["available"])
        self.assertEqual(report["study"]["state"], "UNAVAILABLE")
        self.assertEqual(report["study"]["summary"]["sessions"], 0)
        self.assertIn("Supply both --from and --through", report["study"]["unavailable_reason"])

    def test_inclusive_date_range_and_range_limit(self):
        first = self.today - timedelta(days=5)
        last = self.today
        self.assertEqual(validate_date_range(first, last), (first, last))
        with self.assertRaises(ValueError):
            validate_date_range(first, None)
        with self.assertRaises(ValueError):
            validate_date_range(first, last + timedelta(days=1), maximum_days=5)
        with self.assertRaises(ValueError):
            validate_date_range(last, first)

    def test_attendance_threshold_decisions_use_exact_integer_cross_products(self):
        exact = _summary(
            [{"id": index, "status": "attended" if index <= 17 else "skipped", "trust_state": "trusted"}
             for index in range(1, 21)],
            primary_target=85, secondary_target=75,
        )
        below = _summary(
            [{"id": index, "status": "attended" if index <= 16 else "skipped", "trust_state": "trusted"}
             for index in range(1, 21)],
            primary_target=85, secondary_target=75,
        )
        self.assertTrue(exact["primary_target_met"])
        self.assertTrue(exact["secondary_target_met"])
        self.assertFalse(below["primary_target_met"])
        self.assertTrue(below["secondary_target_met"])
        self.assertIsNone(_summary([], primary_target=85, secondary_target=75)["primary_target_met"])

    def test_iso_week_year_leap_day_month_and_partial_periods(self):
        from pulsecli.analytics import _period_bounds
        weeks = _period_bounds(date(2020, 12, 31), date(2021, 1, 8), "weekly")
        self.assertEqual([row["key"] for row in weeks], ["2020-W53", "2021-W01"])
        self.assertTrue(all(row["partial"] for row in weeks))
        months = _period_bounds(date(2024, 2, 28), date(2024, 3, 2), "monthly")
        self.assertEqual([row["key"] for row in months], ["2024-02", "2024-03"])
        self.assertEqual(months[0]["period_end"], "2024-02-29")
        self.assertTrue(months[0]["partial"] and months[1]["partial"])

    def test_readonly_analytics_preserves_database_fingerprint(self):
        with get_connection(self.db) as connection:
            log_attendance(connection, "M03 Mathematics", "attended", occurred_on=self.today)
        before = self.fingerprint()
        self.read_report()
        self.assertEqual(self.fingerprint(), before)

    def test_out_of_semester_attendance_is_excluded_with_reason(self):
        before_start = self.start - timedelta(days=1)
        with get_connection(self.db) as connection:
            connection.execute(
                "INSERT INTO attendance(subject_id,semester_id,kind,status,occurred_on,note,session_number) VALUES (?,?,?,?,?,?,?)",
                (self.math_id, self.semester_id, "class", "attended", before_start.isoformat(), "legacy range", 77),
            )
        _, report = self.read_report()
        reasons = [item["reason_codes"] for item in report["attendance"]["excluded_records"]]
        self.assertTrue(any("outside_recorded_semester_boundaries" in values for values in reasons))
        self.assertEqual(report["attendance"]["overall"]["completed"], 0)
        self.assertEqual(report["attendance"]["state"], "DATA REVIEW")

    def test_attendance_range_endpoints_are_inclusive(self):
        first = self.today - timedelta(days=4)
        last = self.today - timedelta(days=2)
        with get_connection(self.db) as connection:
            log_attendance(connection, "M03 Mathematics", "attended", occurred_on=first)
            log_attendance(connection, "M03 Mathematics", "skipped", occurred_on=last)
            log_attendance(connection, "M03 Mathematics", "attended", occurred_on=first - timedelta(days=1))
        _, report = self.read_report(first=first, last=last)
        self.assertEqual(report["attendance"]["overall"]["attended"], 1)
        self.assertEqual(report["attendance"]["overall"]["skipped"], 1)
        self.assertEqual(report["attendance"]["overall"]["completed"], 2)

    def test_timer_and_manual_study_provenance_remain_separate(self):
        now = datetime.now().replace(microsecond=0)
        start = now - timedelta(seconds=75)
        end = start + timedelta(seconds=60)
        with get_connection(self.db) as connection:
            save_study_session(connection, "Timer topic", 60, start, end, now=now)
            log_manual_session(connection, "Manual topic", 40, self.today)
        _, report = self.read_report()
        self.assertEqual(report["study"]["summary"]["timer_sessions"], 1)
        self.assertEqual(report["study"]["summary"]["timer_duration_seconds"], 60)
        self.assertEqual(report["study"]["summary"]["manual_estimate_sessions"], 1)
        self.assertEqual(report["study"]["summary"]["manual_estimate_duration_seconds"], 2400)

    def test_invalid_legacy_study_date_is_reported_and_preserved_for_export(self):
        with get_connection(self.db) as connection:
            connection.execute(
                """INSERT INTO study_sessions(topic,topic_key,duration_seconds,started_at,ended_at,session_date,entry_method)
                   VALUES ('Invalid date legacy','invalid date legacy',120,NULL,NULL,'2026-02-30','legacy')"""
            )
        snapshot, report = self.read_report()
        self.assertTrue(any(item["reason_codes"] == ["invalid_calendar_date"] for item in snapshot["study_unplaceable"]))
        self.assertEqual(report["study"]["state"], "DATA REVIEW")
        exported = build_json_export(snapshot, report)
        raw_row = next(row for row in exported["records"]["study_sessions"] if row["topic"] == "Invalid date legacy")
        self.assertEqual(raw_row["trust_state"], "excluded")
        self.assertIn("invalid_calendar_date", raw_row["quality_reason_codes"])


class ExportTests(M03Fixture):
    def setUp(self):
        super().setUp()
        with get_connection(self.db) as connection:
            log_attendance(connection, "M03 Mathematics", "attended", occurred_on=self.today,
                           note='=HYPERLINK("https://bad", "open")')
            log_manual_session(connection, '=SUM(1,1)', 25, self.today)
        self.snapshot, self.report = self.read_report()

    def test_csv_bundle_exact_members_contract_and_field_order(self):
        package = build_csv_bundle(self.snapshot, self.report)
        with zipfile.ZipFile(io.BytesIO(package)) as archive:
            self.assertEqual(tuple(archive.namelist()), CSV_MEMBERS)
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["format"], "pulsecli.analytics-csv")
            self.assertEqual(manifest["format_version"], 1)
            self.assertEqual(manifest["encoding"], "UTF-8")
            self.assertEqual(manifest["newline"], "LF")
            reader = csv.reader(io.StringIO(archive.read("attendance.csv").decode("utf-8")))
            header = next(reader)
            self.assertEqual(header[0:9], ["id", "subject_id", "semester_id", "kind", "status", "occurred_on", "session_number", "scheduled_session_id", "entry_provenance"])
            self.assertEqual(manifest["files"]["attendance.csv"]["columns"], header)
            analytics_rows = list(csv.DictReader(io.StringIO(archive.read("analytics.csv").decode("utf-8"))))
            self.assertTrue(any(row["record_type"] == "study_summary" and row["period_key"] == "study_total" for row in analytics_rows))
            self.assertTrue(any(row["record_type"] == "study_method" and row["entry_method"] == "manual" for row in analytics_rows))

    def test_csv_spreadsheet_formula_safety_and_numeric_fields(self):
        with zipfile.ZipFile(io.BytesIO(build_csv_bundle(self.snapshot, self.report, include_notes=True))) as archive:
            subject_rows = list(csv.DictReader(io.StringIO(archive.read("subjects.csv").decode("utf-8"))))
            study_rows = list(csv.DictReader(io.StringIO(archive.read("study_sessions.csv").decode("utf-8"))))
            attendance_rows = list(csv.DictReader(io.StringIO(archive.read("attendance.csv").decode("utf-8"))))
        self.assertEqual(subject_rows[0]["id"], str(self.math_id))
        self.assertTrue(study_rows[0]["topic"].startswith("'=SUM"))
        self.assertTrue(attendance_rows[0]["note"].startswith("'=HYPERLINK"))
        self.assertEqual(study_rows[0]["duration_seconds"], "1500")
        # CSV uses RFC-style quoting for commas/quotes/newlines and preserves Unicode.
        with get_connection(self.db) as connection:
            log_manual_session(connection, 'Algebra, "Advanced"\nΔ Unit', 11, self.today - timedelta(days=1))
        with get_readonly_connection(self.db) as connection:
            first, last = validate_date_range(None, None, semester_start=self.start.isoformat(), semester_end=self.end.isoformat())
            snapshot = load_analytics_snapshot(connection, self.semester_id, date_from=first, date_through=last, as_of=self.today)
            report = build_analytics(snapshot, date_from=first, date_through=last)
        with zipfile.ZipFile(io.BytesIO(build_csv_bundle(snapshot, report))) as archive:
            expanded = list(csv.DictReader(io.StringIO(archive.read("study_sessions.csv").decode("utf-8"), newline="")))
        self.assertTrue(any(row["topic"] == 'Algebra, "Advanced"\nΔ Unit' for row in expanded))

    def test_csv_omits_notes_by_default(self):
        with get_connection(self.db) as connection:
            tomorrow = self.today + timedelta(days=1)
            add_rule(connection, "M03 Mathematics", weekday=tomorrow.isoweekday(), starts_at="09:00", ends_at="10:00",
                     active_from=tomorrow, active_through=tomorrow, kind="class", note="Sensitive room note")
            generate_timetable(connection, self.semester_id)
            occurrence_id = int(connection.execute(
                "SELECT id FROM scheduled_sessions WHERE subject_id=? AND status='scheduled' ORDER BY id DESC LIMIT 1",
                (self.math_id,),
            ).fetchone()[0])
            cancel_session(connection, occurrence_id, reason="Sensitive cancellation reason")
        with get_readonly_connection(self.db) as connection:
            first, last = validate_date_range(None, None, semester_start=self.start.isoformat(), semester_end=self.end.isoformat())
            snapshot = load_analytics_snapshot(connection, self.semester_id, date_from=first, date_through=last, as_of=self.today)
            report = build_analytics(snapshot, date_from=first, date_through=last)
        with zipfile.ZipFile(io.BytesIO(build_csv_bundle(snapshot, report))) as archive:
            row = next(csv.DictReader(io.StringIO(archive.read("attendance.csv").decode("utf-8"))))
            schedule_rows = list(csv.DictReader(io.StringIO(archive.read("scheduled_sessions.csv").decode("utf-8"))))
        self.assertEqual(row["note"], "")
        self.assertTrue(schedule_rows)
        self.assertTrue(all(not item["note"] and not item["cancellation_reason"] for item in schedule_rows))
        with zipfile.ZipFile(io.BytesIO(build_csv_bundle(snapshot, report, include_notes=True))) as archive:
            schedule_rows_with_notes = list(csv.DictReader(io.StringIO(archive.read("scheduled_sessions.csv").decode("utf-8"))))
        self.assertTrue(any(item["note"] == "Sensitive room note" for item in schedule_rows_with_notes))
        self.assertTrue(any(item["cancellation_reason"] == "Sensitive cancellation reason" for item in schedule_rows_with_notes))
        manifest = json.loads(zipfile.ZipFile(io.BytesIO(build_csv_bundle(snapshot, report))).read("manifest.json"))
        self.assertFalse(manifest["notes_included"])

    def test_json_preserves_original_text_nulls_ids_and_trust(self):
        document = build_json_export(self.snapshot, self.report)
        validate_json_export(document)
        attendance = document["records"]["attendance"][0]
        self.assertEqual(attendance["id"], 1)
        self.assertNotIn("note", attendance)
        study = document["records"]["study_sessions"][0]
        self.assertEqual(study["topic"], "=SUM(1,1)")
        self.assertEqual(study["entry_method"], "manual")
        self.assertEqual(attendance["trust_state"], "trusted")
        self.assertIsNone(attendance["scheduled_session_id"])
        self.assertEqual(attendance["entry_provenance"], "unknown")

    def test_json_include_notes_and_version_validation(self):
        document = build_json_export(self.snapshot, self.report, include_notes=True)
        self.assertTrue(document["records"]["attendance"][0]["note"])
        invalid = dict(document)
        invalid["format_version"] = 2
        with self.assertRaises(ValueError):
            validate_json_export(invalid)
        invalid = dict(document)
        invalid.pop("data_quality")
        with self.assertRaises(ValueError):
            validate_json_export(invalid)
        invalid = dict(document)
        invalid["schema_version"] = True
        with self.assertRaises(ValueError):
            validate_json_export(invalid)
        invalid = dict(document)
        invalid["records"] = dict(document["records"])
        invalid["records"]["attendance"] = ["not-a-record-object"]
        with self.assertRaises(ValueError):
            validate_json_export(invalid)

    def test_atomic_output_refuses_existing_destination_and_preserves_database(self):
        output = self.root / "out.json"
        output.write_text("original", encoding="utf-8")
        before = self.fingerprint()
        with self.assertRaises(PulseDatabaseError):
            publish_bytes_atomically(b"new", output, self.db)
        self.assertEqual(output.read_text(encoding="utf-8"), "original")
        self.assertEqual(self.fingerprint(), before)
        publish_bytes_atomically(b"new", output, self.db, overwrite=True)
        self.assertEqual(output.read_bytes(), b"new")
        self.assertEqual(self.fingerprint(), before)

    def test_export_rejects_database_alias_and_reserved_sidecar(self):
        with self.assertRaises(PulseDatabaseError):
            publish_bytes_atomically(b"x", self.db, self.db, overwrite=True)
        with self.assertRaises(PulseDatabaseError):
            publish_bytes_atomically(b"x", Path(str(self.db) + "-wal"), self.db)

    def test_atomic_publication_failure_leaves_no_partial_file(self):
        output = self.root / "fault.json"
        with mock.patch("pulsecli.export.os.link", side_effect=OSError("injected failure")):
            with self.assertRaises(PulseDatabaseError):
                publish_bytes_atomically(b"payload", output, self.db)
        self.assertFalse(output.exists())
        self.assertEqual(list(self.root.glob(".fault.json.*.tmp")), [])

    def test_json_round_trip_is_valid_json_and_export_format(self):
        payload = serialize_json_export(self.snapshot, self.report)
        document = json.loads(payload.decode("utf-8"))
        validate_json_export(document)
        self.assertEqual(document["format"], "pulsecli.analytics-export")


class PortableBackupTests(M03Fixture):
    def make_v4_database(self, path: Path) -> Path:
        raw = _connect(path)
        try:
            raw.execute("BEGIN")
            raw.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            for version, migration in enumerate((_migration_1, _migration_2, _migration_3, _migration_4), 1):
                migration(raw)
                raw.execute("INSERT INTO schema_migrations(version,name) VALUES (?,?)", (version, MIGRATION_NAMES[version]))
                raw.execute(f"PRAGMA user_version={version}")
            sem_id = add_semester(raw, "Old v4 Semester", self.start, self.end)
            add_subject(raw, "Old v4 Subject", semester_name="Old v4 Semester")
            raw.commit()
        finally:
            raw.close()
        self.assertEqual(_validate_database_file(path), 4)
        return path

    def test_create_inspect_preview_restore_and_two_member_contract(self):
        with get_connection(self.db) as connection:
            log_attendance(connection, "M03 Mathematics", "attended", occurred_on=self.today)
            log_manual_session(connection, "Portable backup test", 22, self.today)
        package = self.make_portable_package()
        original_package_hash = hashlib.sha256(package.read_bytes()).hexdigest()
        with zipfile.ZipFile(package) as archive:
            self.assertEqual(set(archive.namelist()), {MANIFEST_MEMBER, DATABASE_MEMBER})
            self.assertEqual(len(archive.namelist()), 2)
            manifest = json.loads(archive.read(MANIFEST_MEMBER))
            snapshot = archive.read(DATABASE_MEMBER)
            self.assertEqual(manifest["format"], "pulsecli.portable-backup")
            self.assertEqual(manifest["format_version"], 1)
            self.assertEqual(manifest["database"]["filename"], "database.sqlite3")
            self.assertEqual(manifest["database"]["size_bytes"], len(snapshot))
            self.assertEqual(manifest["database"]["sha256"], hashlib.sha256(snapshot).hexdigest())
            self.assertIsInstance(manifest["table_counts"], dict)
            self.assertIsInstance(manifest["data_quality_counts"], dict)
        before = self.fingerprint()
        inspected = inspect_portable_backup(package)
        self.assertTrue(inspected["valid"])
        self.assertEqual(inspected["source_schema_version"], 5)
        self.assertEqual(inspected["resulting_schema_version"], 5)
        self.assertEqual(self.fingerprint(), before)
        restored_path = self.root / "restored.db"
        restored, safety, details = restore_portable_backup(package, restored_path, confirm=True)
        self.assertTrue(restored.exists())
        self.assertIsNone(safety)
        self.assertEqual(details["resulting_schema_version"], 5)
        self.assertEqual(hashlib.sha256(package.read_bytes()).hexdigest(), original_package_hash)
        with get_readonly_connection(restored) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM study_sessions").fetchone()[0], 1)

    def test_v4_portable_package_previews_staged_migration_to_v5(self):
        old = self.make_v4_database(self.root / "legacy-v4.db")
        package = self.root / "legacy-v4.pulsebackup"
        create_portable_backup(old, package)
        preview = inspect_portable_backup(package)
        self.assertEqual(preview["source_schema_version"], 4)
        self.assertEqual(preview["resulting_schema_version"], 5)
        self.assertTrue(preview["migration_required"])
        restored, safety, details = restore_portable_backup(package, self.root / "v4-restored.db", confirm=True)
        self.assertEqual(details["resulting_schema_version"], 5)
        self.assertTrue(restored.exists())
        self.assertIsNone(safety)

    def test_restore_over_existing_database_preserves_safety_copy(self):
        package = self.make_portable_package()
        with get_connection(self.db) as connection:
            add_subject(connection, "Only in destination", code="DEST")
        restored, safety, details = restore_portable_backup(package, self.db, confirm=True)
        self.assertEqual(restored, self.db.resolve())
        self.assertIsNotNone(safety)
        self.assertTrue(safety.exists())
        self.assertEqual(details["resulting_schema_version"], 5)
        with get_readonly_connection(self.db) as connection:
            names = [row["name"] for row in connection.execute("SELECT name FROM subjects ORDER BY name")]
        self.assertNotIn("Only in destination", names)

    def test_failed_portable_restore_preserves_active_destination(self):
        package = self.make_portable_package()
        broken = self.root / "broken.pulsebackup"
        broken.write_bytes(package.read_bytes()[:-17])
        before = self.fingerprint()
        with self.assertRaises(ValueError):
            restore_portable_backup(broken, self.db, confirm=True)
        self.assertEqual(self.fingerprint(), before)

    def test_create_portable_rejects_active_database_and_reserved_destinations(self):
        with self.assertRaises(PulseDatabaseError):
            create_portable_backup(self.db, self.db, overwrite=True)
        with self.assertRaises(PulseDatabaseError):
            create_portable_backup(self.db, Path(str(self.db) + "-wal"))

    def test_future_schema_snapshot_is_rejected(self):
        future = self.root / "future.db"
        backup_database(self.db, future)
        connection = sqlite3.connect(future)
        try:
            connection.execute("PRAGMA user_version=6")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(PulseDatabaseError):
            create_portable_backup(future, self.root / "future.pulsebackup")

    def test_json_database_member_that_is_not_sqlite_is_rejected(self):
        package = self.root / "not-sqlite.pulsebackup"
        payload = b"not an sqlite database"
        digest = hashlib.sha256(payload).hexdigest()
        manifest = {
            "format": "pulsecli.portable-backup", "format_version": 1,
            "application_version": "1.3.0.dev0", "schema_version": 5,
            "created_at_utc": "2026-12-04T00:00:00Z",
            "database": {"filename": "database.sqlite3", "size_bytes": len(payload), "sha256": digest},
        }
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr(MANIFEST_MEMBER, json.dumps(manifest))
            archive.writestr(DATABASE_MEMBER, payload)
        with self.assertRaises(PulseDatabaseError):
            inspect_portable_backup(package)

    def test_restore_preserves_original_package_bytes(self):
        package = self.make_portable_package()
        original = hashlib.sha256(package.read_bytes()).hexdigest()
        restore_portable_backup(package, self.root / "restore-copy.db", confirm=True)
        self.assertEqual(hashlib.sha256(package.read_bytes()).hexdigest(), original)

    def test_restore_requires_explicit_confirmation(self):
        package = self.make_portable_package()
        destination = self.root / "confirm.db"
        with self.assertRaises(ValueError):
            restore_portable_backup(package, destination, confirm=False)
        self.assertFalse(destination.exists())

    def test_preview_does_not_modify_active_database_or_package(self):
        package = self.make_portable_package()
        db_before = self.fingerprint()
        package_before = hashlib.sha256(package.read_bytes()).hexdigest()
        inspect_portable_backup(package)
        self.assertEqual(self.fingerprint(), db_before)
        self.assertEqual(hashlib.sha256(package.read_bytes()).hexdigest(), package_before)

    def test_corrupt_truncated_and_extra_member_packages_are_rejected(self):
        package = self.make_portable_package()
        truncated = self.root / "truncated.pulsebackup"
        truncated.write_bytes(package.read_bytes()[:-12])
        with self.assertRaises(ValueError):
            inspect_portable_backup(truncated)
        extra = self.root / "extra.pulsebackup"
        with zipfile.ZipFile(package) as src, zipfile.ZipFile(extra, "w") as dst:
            for name in src.namelist():
                dst.writestr(name, src.read(name))
            dst.writestr("unexpected.txt", b"no")
        with self.assertRaises(ValueError):
            inspect_portable_backup(extra)

    def test_duplicate_member_and_duplicate_manifest_keys_are_rejected(self):
        package = self.make_portable_package()
        with zipfile.ZipFile(package) as src:
            raw_db = src.read(DATABASE_MEMBER)
            manifest = src.read(MANIFEST_MEMBER)
        duplicate = self.root / "duplicate.pulsebackup"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(duplicate, "w") as archive:
                archive.writestr(MANIFEST_MEMBER, manifest)
                archive.writestr(DATABASE_MEMBER, raw_db)
                archive.writestr(DATABASE_MEMBER, raw_db)
        with self.assertRaises(ValueError):
            inspect_portable_backup(duplicate)
        dupkey = self.root / "dupkey.pulsebackup"
        malformed_manifest = b'{"format":"pulsecli.portable-backup","format":"x"}'
        with zipfile.ZipFile(dupkey, "w") as archive:
            archive.writestr(MANIFEST_MEMBER, malformed_manifest)
            archive.writestr(DATABASE_MEMBER, raw_db)
        with self.assertRaises(ValueError):
            inspect_portable_backup(dupkey)

    def test_invalid_hash_and_schema_claim_are_rejected(self):
        package = self.make_portable_package()
        with zipfile.ZipFile(package) as src:
            manifest = json.loads(src.read(MANIFEST_MEMBER))
            raw_db = src.read(DATABASE_MEMBER)
        for name, edit in (("bad-hash.pulsebackup", lambda m: m["database"].update(sha256="0" * 64)),
                           ("bad-schema.pulsebackup", lambda m: m.update(schema_version=4))):
            changed = json.loads(json.dumps(manifest))
            edit(changed)
            target = self.root / name
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(MANIFEST_MEMBER, json.dumps(changed))
                archive.writestr(DATABASE_MEMBER, raw_db)
            with self.assertRaises(ValueError):
                inspect_portable_backup(target)

    def test_unsafe_member_paths_and_symlink_members_are_rejected(self):
        package = self.make_portable_package()
        with zipfile.ZipFile(package) as src:
            raw_db = src.read(DATABASE_MEMBER)
            manifest = src.read(MANIFEST_MEMBER)
        for target_name, member_name, attrs in (
            ("traversal.pulsebackup", "../database.sqlite3", 0),
            ("symlink.pulsebackup", DATABASE_MEMBER, (stat_mode_symlink := (0o120777 << 16))),
        ):
            target = self.root / target_name
            with zipfile.ZipFile(target, "w") as archive:
                archive.writestr(MANIFEST_MEMBER, manifest)
                info = zipfile.ZipInfo(member_name)
                if attrs:
                    info.create_system = 3
                    info.external_attr = attrs
                archive.writestr(info, raw_db)
            with self.assertRaises(ValueError):
                inspect_portable_backup(target)

    def test_unsupported_compression_and_oversize_limits_are_rejected(self):
        package = self.make_portable_package()
        with zipfile.ZipFile(package) as src:
            manifest = src.read(MANIFEST_MEMBER)
            raw_db = src.read(DATABASE_MEMBER)
        compressed = self.root / "bzip.pulsebackup"
        with zipfile.ZipFile(compressed, "w", compression=zipfile.ZIP_BZIP2) as archive:
            archive.writestr(MANIFEST_MEMBER, manifest)
            archive.writestr(DATABASE_MEMBER, raw_db)
        with self.assertRaises(ValueError):
            inspect_portable_backup(compressed)
        with mock.patch("pulsecli.portable_backup.MAX_DATABASE_BYTES", 10):
            with self.assertRaises(ValueError):
                inspect_portable_backup(package)
        with mock.patch("pulsecli.portable_backup.MAX_MANIFEST_BYTES", 10):
            with self.assertRaises(ValueError):
                inspect_portable_backup(package)
        with mock.patch("pulsecli.portable_backup.MAX_PACKAGE_BYTES", 10):
            with self.assertRaises(ValueError):
                inspect_portable_backup(package)

    def test_existing_destination_requires_overwrite_and_is_preserved(self):
        destination = self.root / "existing.pulsebackup"
        destination.write_bytes(b"keep me")
        before = destination.read_bytes()
        with self.assertRaises(PulseDatabaseError):
            create_portable_backup(self.db, destination)
        self.assertEqual(destination.read_bytes(), before)
        create_portable_backup(self.db, destination, overwrite=True)
        self.assertNotEqual(destination.read_bytes(), before)


class M03CliTests(M03Fixture):
    def invoke(self, *args):
        runner = CliRunner()
        return runner.invoke(app, ["--db", str(self.db), *args])

    def test_analytics_and_exports_cli(self):
        with get_connection(self.db) as connection:
            log_attendance(connection, "M03 Mathematics", "attended", occurred_on=self.today)
        result = self.invoke("analytics", "semester", "M03 Semester")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("M03 Semester", result.stdout)
        csv_path = self.root / "cli-export.zip"
        result = self.invoke("export", "csv", str(csv_path), "--semester", "M03 Semester")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertTrue(csv_path.exists())
        json_path = self.root / "cli-export.json"
        result = self.invoke("export", "json", str(json_path), "--semester", "M03 Semester")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertTrue(json_path.exists())

    def test_legacy_backup_and_portable_command_groups_coexist(self):
        legacy = self.root / "legacy.db"
        result = self.invoke("backup", str(legacy))
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertTrue(legacy.exists())
        portable = self.root / "portable.pulsebackup"
        result = self.invoke("portable-backup", "create", str(portable))
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke("portable-backup", "inspect", str(portable))
        self.assertEqual(result.exit_code, 0, result.stdout)
        result = self.invoke("portable-backup", "restore-preview", str(portable))
        self.assertEqual(result.exit_code, 0, result.stdout)


if __name__ == "__main__":
    unittest.main()
