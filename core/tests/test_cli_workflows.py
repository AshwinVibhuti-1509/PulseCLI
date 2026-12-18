"""PULSE-M04 read-only daily workflow and terminal presentation regressions."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from rich.console import Console
from typer.testing import CliRunner

from pulsecli.academics import add_semester
from pulsecli.attendance import add_subject, log_attendance
from pulsecli.cli import app
from pulsecli.database import get_connection
from pulsecli.study import _timer_panel, log_manual_session, run_pomodoro
from pulsecli.timetable import add_additional_session, add_rule, cancel_session, generate_timetable


class CliWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="pulse-m04-workflow-")
        self.root = Path(self.temp.name)
        self.db = self.root / "college records Ω.db"
        self.day = date.today()
        self.runner = CliRunner()
        with get_connection(self.db) as connection:
            self.semester_id = add_semester(
                connection, "M04 Semester", self.day - timedelta(days=7),
                self.day + timedelta(days=21), make_current=True,
            )
            self.subject_id = add_subject(connection, "Mathematics Ω", semester_name="M04 Semester")
            self.occurrence_id = add_additional_session(
                connection, "Mathematics Ω", scheduled_on=self.day,
                starts_at="09:00", ends_at="10:00", semester_id=self.semester_id,
                room="Room Ω",
            )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def invoke(self, *args: str):
        return self.runner.invoke(app, ["--db", str(self.db), *args])

    def test_today_pending_occurrence_is_not_inferred_as_skipped_and_is_read_only(self) -> None:
        before = self.db.read_bytes()
        result = self.invoke("today", "--date", self.day.isoformat())
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn(self.day.isoformat(), result.stdout)
        self.assertIn("M04 Semester", result.stdout)
        self.assertIn(f"{self.occurrence_id}", result.stdout)
        self.assertIn("PENDING", result.stdout)
        self.assertIn("not treated as skipped", result.stdout)
        self.assertNotIn("SKIPPED", result.stdout)
        self.assertIn("0 attended / 0 skipped", result.stdout)
        self.assertEqual(self.db.read_bytes(), before)

    def test_today_displays_only_explicit_trusted_linked_outcome(self) -> None:
        with get_connection(self.db) as connection:
            record_id = log_attendance(
                connection, "Mathematics Ω", "attended", scheduled_session_id=self.occurrence_id,
            )
        before = self.db.read_bytes()
        result = self.invoke("today", "--semester", "M04 Semester", "--date", self.day.isoformat())
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("ATTENDED", result.stdout)
        self.assertIn(f"attendance #{record_id}", result.stdout)
        self.assertIn("1 attended / 0 skipped (1 total)", result.stdout)
        self.assertEqual(self.db.read_bytes(), before)

    def test_unlinked_unresolved_record_is_reported_separately_not_attached_to_occurrence(self) -> None:
        with get_connection(self.db) as connection:
            cursor = connection.execute(
                """INSERT INTO attendance
                   (subject_id,semester_id,kind,status,occurred_on,note,session_number)
                   VALUES (?,?,?,?,?,?,NULL)""",
                (self.subject_id, self.semester_id, "class", "skipped", self.day.isoformat(), "legacy unresolved"),
            )
            record_id = int(cursor.lastrowid)
        result = self.invoke("today", "--date", self.day.isoformat())
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("PENDING", result.stdout)
        self.assertIn("Unlinked attendance records", result.stdout)
        self.assertIn(f"#{record_id}", result.stdout)
        self.assertIn("UNRESOLVED", result.stdout)
        self.assertIn("Data review", result.stdout)
        self.assertIn("unresolved attendance IDs", result.stdout)

    def test_ambiguous_schedule_identity_is_visible_and_not_assumed_completed(self) -> None:
        with get_connection(self.db) as connection:
            connection.execute(
                "UPDATE scheduled_sessions SET identity_conflict=1 WHERE id=?", (self.occurrence_id,)
            )
        result = self.invoke("today", "--date", self.day.isoformat())
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("AMBIGUOUS", result.stdout)
        normalized = " ".join(result.stdout.split())
        self.assertIn("AMBIGUOUS", normalized)
        self.assertIn("pending", normalized)
        self.assertIn("review", normalized)
        self.assertNotIn("SKIPPED", result.stdout)

    def test_today_invalid_date_missing_database_and_missing_semester_keep_distinct_errors(self) -> None:
        invalid = self.invoke("today", "--date", "2026-02-30")
        self.assertEqual(invalid.exit_code, 1, invalid.stdout)
        self.assertIn("not a valid calendar date", invalid.stdout)

        missing_db = self.runner.invoke(app, ["--db", str(self.root / "missing.db"), "today"])
        self.assertEqual(missing_db.exit_code, 2, missing_db.stdout)
        self.assertIn("Run 'pulse init'", " ".join(missing_db.stdout.split()))
        self.assertFalse((self.root / "missing.db").exists())

        with get_connection(self.db) as connection:
            connection.execute("UPDATE semesters SET is_current=0")
        missing_semester = self.invoke("today")
        self.assertEqual(missing_semester.exit_code, 1, missing_semester.stdout)
        self.assertIn("No current semester", missing_semester.stdout)

    def test_today_compact_layout_preserves_ids_dates_counts_and_reasons_at_narrow_widths(self) -> None:
        for width in (120, 80, 60, 40):
            stream = StringIO()
            patched_console = Console(file=stream, width=width, force_terminal=False, color_system=None)
            with patch("pulsecli.cli.console", patched_console):
                result = self.invoke("today", "--date", self.day.isoformat())
            self.assertEqual(result.exit_code, 0, result.stdout)
            output = " ".join(stream.getvalue().split())
            self.assertIn(str(self.occurrence_id), output)
            self.assertIn(self.day.isoformat(), output)
            self.assertIn("Mathematics Ω", output)
            self.assertIn("PENDING", output)
            self.assertIn("not treated as skipped", output)
            self.assertIn("0 attended / 0 skipped", output)

    def test_ascii_and_no_color_preserve_user_text_and_suppress_styling(self) -> None:
        stream = StringIO()
        patched_console = Console(file=stream, width=120, force_terminal=True, color_system="standard")
        with patch("pulsecli.cli.console", patched_console):
            result = self.invoke("--ascii", "--no-color", "today", "--date", self.day.isoformat())
        self.assertEqual(result.exit_code, 0, result.stdout)
        output = stream.getvalue()
        self.assertNotIn("\x1b[", output)
        self.assertIn("+", output)
        self.assertNotIn("┏", output)
        self.assertIn("Mathematics Ω", output)
        self.assertIn("Room Ω", output)
        self.assertIn("09:00-10:00", output)

    def test_ascii_mode_covers_dashboard_and_pomodoro_decoration(self) -> None:
        with get_connection(self.db) as connection:
            log_manual_session(connection, "Algorithms Ω", 25, self.day)
        dashboard_stream = StringIO()
        dashboard_console = Console(file=dashboard_stream, width=120, force_terminal=True, color_system="standard")
        with patch("pulsecli.cli.console", dashboard_console):
            dashboard = self.invoke("--ascii", "--no-color", "stats", "--days", "7")
        self.assertEqual(dashboard.exit_code, 0, dashboard.stdout)
        dashboard_output = dashboard_stream.getvalue()
        self.assertNotIn("\x1b[", dashboard_output)
        for glyph in ("┏", "┓", "┗", "━", "│", "·", "—"):
            self.assertNotIn(glyph, dashboard_output)
        self.assertIn("Algorithms Ω", dashboard_output)
        self.assertIn("+", dashboard_output)

        timer_stream = StringIO()
        timer_console = Console(file=timer_stream, width=120, force_terminal=True, color_system="standard")
        with patch("pulsecli.cli.console", timer_console), patch(
            "pulsecli.study.datetime", datetime
        ), patch("pulsecli.study.run_countdown", return_value=(0, True)):
            timer = self.invoke("--ascii", "--no-color", "study", "timer", "Topic Ω", "--minutes", "1", "--break-minutes", "0")
        self.assertEqual(timer.exit_code, 0, timer.stdout)
        timer_output = timer_stream.getvalue()
        self.assertNotIn("\x1b[", timer_output)
        self.assertNotIn("·", timer_output)
        self.assertIn("Topic Ω / 1 minutes", timer_output)

        panel_stream = StringIO()
        Console(file=panel_stream, width=80, force_terminal=False, color_system=None).print(
            _timer_panel("Topic Ω", 5, 60, "TIMER", ascii_output=True)
        )
        panel_output = panel_stream.getvalue()
        self.assertNotIn("╭", panel_output)
        self.assertNotIn("·", panel_output)
        self.assertIn("Topic Ω", panel_output)

        # The separately rendered break countdown must receive the same mode.
        with get_connection(self.db) as connection, patch(
            "pulsecli.study.run_countdown", return_value=(0, False)
        ) as countdown:
            run_pomodoro(connection, timer_console, "Break topic Ω", 1, 1, ascii_output=True)
        self.assertEqual(countdown.call_count, 2)
        self.assertTrue(all(call.kwargs.get("ascii_output") is True for call in countdown.call_args_list))

    def test_no_color_environment_variable_is_respected(self) -> None:
        stream = StringIO()
        patched_console = Console(file=stream, width=120, force_terminal=True, color_system="standard")
        with patch.dict(os.environ, {"NO_COLOR": "1"}), patch("pulsecli.cli.console", patched_console):
            result = self.invoke("today", "--date", self.day.isoformat())
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertNotIn("\x1b[", stream.getvalue())

    def test_timer_uses_existing_deterministic_test_seam_without_waiting(self) -> None:
        class FixedDateTime(datetime):
            calls = 0

            @classmethod
            def now(cls, tz=None):
                cls.calls += 1
                value = datetime(2026, 11, 25, 10, 0, 0) + timedelta(seconds=60 if cls.calls > 1 else 0)
                return cls.fromisoformat(value.isoformat())

        with patch("pulsecli.study.datetime", FixedDateTime), patch(
            "pulsecli.study.run_countdown", return_value=(60, True)
        ):
            result = self.invoke("study", "timer", "Discrete Mathematics", "--minutes", "1", "--break-minutes", "0")
        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("Logged 1m", result.stdout)
        history = self.invoke("study", "history")
        self.assertEqual(history.exit_code, 0, history.stdout)
        normalized_history = " ".join(history.stdout.split())
        self.assertIn("Discrete", normalized_history)
        self.assertIn("Mathematics", normalized_history)
        self.assertIn("timer", history.stdout)

    def test_compact_reports_preserve_full_identity_and_metrics_at_40_60_80_120_columns(self) -> None:
        long_subject = "A rather lengthy mathematics subject"
        long_topic = "Algorithms and data structures study log"
        with get_connection(self.db) as connection:
            add_subject(connection, long_subject, semester_name="M04 Semester")
            long_occurrence_id = add_additional_session(
                connection, long_subject, scheduled_on=self.day,
                starts_at="11:00", ends_at="12:00", semester_id=self.semester_id,
                room="Engineering Laboratory Ω",
            )
            long_record_id = log_attendance(
                connection, long_subject, "attended", occurred_on=self.day,
                scheduled_session_id=long_occurrence_id,
            )
            # Retain an explicitly unresolved review row alongside the trusted
            # link so compact views must preserve both data and review states.
            connection.execute(
                "INSERT INTO attendance(subject_id,semester_id,kind,status,occurred_on,note,session_number) "
                "VALUES(?,?,?,?,?,?,NULL)",
                (self.subject_id, self.semester_id, "class", "skipped", self.day.isoformat(), "unresolved legacy review"),
            )
            study_record_id = log_manual_session(connection, long_topic, 45, self.day)
            add_rule(
                connection, long_subject, weekday=self.day.isoweekday() % 7 + 1,
                starts_at="11:00", ends_at="12:00", semester_id=self.semester_id,
            )
            generate_timetable(connection, self.semester_id)
            cancel_session(connection, self.occurrence_id, "narrow report fixture")

        subject_words = tuple(long_subject.split())
        commands = (
            (("today", "--date", self.day.isoformat()), subject_words + ("ATTENDED", f"attendance #{long_record_id}", "UNRESOLVED", "unresolved attendance IDs")),
            (("attendance", "report"), subject_words + ("100.00%", "Class", "Lab", "Overall")),
            (("stats", "--days", "7"), subject_words + ("100.0%",)),
            (("forecast",), ("Attendance forecast", "Class", "Lab", "Overall", "Future eligible", "Maximum possible")),
            (("forecast", "scenario", long_subject, "--attend", "1", "--skip", "0", "--semester", "M04 Semester"), subject_words + ("hypothetical",)),
            (("analytics", "semester", "M04 Semester"), subject_words + ("Overall", "Class", "Lab")),
            (("analytics", "subject", long_subject, "--semester", "M04 Semester"), subject_words + ("Overall",)),
            (("analytics", "subject", "Mathematics Ω", "--semester", "M04 Semester"), ("NO DATA", "Overall")),
            (("analytics", "weekly", "--semester", "M04 Semester"), ("Weekly history", "Attended")),
            (("analytics", "monthly", "--semester", "M04 Semester"), ("Monthly history", "Attended")),
            (("timetable", "week", "--date", self.day.isoformat()), subject_words + (str(long_occurrence_id), self.day.isoformat())),
            (("timetable", "calendar", "--month", self.day.strftime("%Y-%m"), "--semester", "M04 Semester"), subject_words + (str(long_occurrence_id),)),
            (("timetable", "session", "list", "--semester", "M04 Semester"), subject_words + (str(long_occurrence_id), f"Attendance record ID: #{long_record_id}")),
            (("attendance", "history"), subject_words + (str(long_record_id), self.day.isoformat(), "class", "ATTENDED")),
            (("study", "history"), (long_topic, str(study_record_id), "45")),
            (("study", "report", "--days", "7"), (long_topic, "45")),
        )
        for width in (40, 60, 80, 120):
            for args, markers in commands:
                with self.subTest(width=width, command=args):
                    stream = StringIO()
                    narrow_console = Console(file=stream, width=width, force_terminal=False, color_system=None)
                    with patch("pulsecli.cli.console", narrow_console):
                        result = self.invoke(*args)
                    self.assertEqual(result.exit_code, 0, f"{args!r}: {result.output}")
                    output = " ".join((stream.getvalue() + result.output).split())
                    for marker in markers:
                        self.assertIn(marker, output, f"{args!r} at {width} columns")
                    if args == ("forecast",):
                        self.assertTrue(
                            "Trusted attended / completed" in output or "Trusted A/T" in output,
                            f"forecast count label missing at {width} columns",
                        )
                    if args == ("attendance", "report"):
                        self.assertTrue("1 / 1" in output or "1/1" in output,
                                        f"attendance counts missing at {width} columns")
                    self.assertNotIn("…", output, f"{args!r} at {width} columns truncated a value")

    def test_manual_study_and_analytics_are_explicit_and_repeatable(self) -> None:
        result = self.invoke("study", "log", "Algorithms", "45", "--date", self.day.isoformat())
        self.assertEqual(result.exit_code, 0, result.stdout)
        before = self.db.read_bytes()
        report = self.invoke("analytics", "semester", "M04 Semester")
        self.assertEqual(report.exit_code, 0, report.stdout)
        self.assertIn("Manual estimate", report.stdout)
        self.assertIn("1", report.stdout)
        history = self.invoke("study", "history")
        self.assertEqual(history.exit_code, 0, history.stdout)
        self.assertIn("Algorithms", " ".join(history.stdout.split()))
        self.assertEqual(self.db.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
