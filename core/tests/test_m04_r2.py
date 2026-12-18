"""Read-only diagnostic boundary on genuine generated schema-v5 data."""
import hashlib
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from pulsecli.academics import add_semester
from pulsecli.attendance import add_subject, log_attendance
from pulsecli.cli import app
from pulsecli.database import PulseDatabaseError, get_connection, get_readonly_connection
from pulsecli.timetable import add_rule, generate_timetable


class DailyDiagnosticTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "generated.db"
        self.day = date.today()
        with get_connection(self.db) as con:
            semester = add_semester(con, "Term", self.day - timedelta(days=1),
                                    self.day + timedelta(days=8), make_current=True)
            add_subject(con, "Math", semester_name="Term")
            add_rule(con, "Math", weekday=self.day.isoweekday(), starts_at="09:00",
                     ends_at="10:00", semester_id=semester)
            generate_timetable(con, semester)
            self.occ = con.execute("SELECT id FROM scheduled_sessions WHERE scheduled_on=?",
                                   (self.day.isoformat(),)).fetchone()[0]
            self.other = log_attendance(con, "Math", "attended", occurred_on=self.day, session_number=7)
            self.link = log_attendance(con, "Math", "attended", occurred_on=self.day,
                                       scheduled_session_id=self.occ)

    def read(self, db, day, code=0):
        before = hashlib.sha256(db.read_bytes()).digest()
        result = CliRunner().invoke(app, ["--db", str(db), "today", "--date", day.isoformat()])
        self.assertEqual(hashlib.sha256(db.read_bytes()).digest(), before)
        self.assertEqual(result.exit_code, code, (result.output, result.exception))
        return " ".join(result.output.split())

    def corrupt(self):
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute("UPDATE scheduled_sessions SET status='cancelled', "
                        "cancellation_reason='rescheduled' WHERE id=?", (self.occ,))

    def test_valid_generated_schedule_keeps_explicit_and_independent_totals(self):
        text = self.read(self.db, self.day)
        self.assertIn("Timetable coverage: COMPLETE", text)
        self.assertIn("2 attended / 0 skipped (2 total)", text)
        self.assertIn(f"attendance #{self.link}", text)
        self.assertIn(f"Attendance #{self.other}", text)
        self.assertNotIn("DIAGNOSTIC", text)

    def test_rejected_link_masks_missing_replacement_without_authorizing_a_summary(self):
        self.corrupt()
        before = self.db.read_bytes()
        with self.assertRaisesRegex(PulseDatabaseError, f"Attendance record #{self.link} is inconsistent"):
            with get_readonly_connection(self.db):
                self.fail("Unexpected validation success")
        self.assertEqual(self.db.read_bytes(), before)
        copy = self.db.with_name("unlinked-copy.db")
        shutil.copyfile(self.db, copy)
        with closing(sqlite3.connect(copy)) as con, con:
            con.execute("UPDATE attendance SET scheduled_session_id=NULL WHERE id=?", (self.link,))
        error = self.read(copy, self.day, 2)
        self.assertIn(f"Cancelled occurrence #{self.occ} is marked rescheduled but has no replacement", error)
        self.assertNotIn("DIAGNOSTIC", error)
        text = self.read(self.db, self.day)
        self.assertIn("UNVALIDATED", text)
        self.assertIn("DIAGNOSTIC ONLY", text)
        self.assertIn("Normal validation has not succeeded", text)
        self.assertIn("Further domain errors may exist", text)
        self.assertIn(f"Attendance record #{self.link} is inconsistent with its linked scheduled occurrence.", text)
        self.assertIn(f"occurrence #{self.occ}", text.lower())
        for claim in ("Trusted attendance", "attended /", "total)", "%", "Timetable coverage:",
                      "coverage is verified", "No scheduled occurrences", "PENDING", "ATTENDED"):
            self.assertNotIn(claim, text)

    def test_rejection_outside_selected_day_preempts_coverage_and_empty_day_claims(self):
        self.corrupt()
        with patch("pulsecli.cli.get_generation_status", side_effect=AssertionError("unsafe coverage")):
            text = self.read(self.db, self.day + timedelta(days=1))
        self.assertIn(f"Attendance record #{self.link}", text)
        self.assertIn(f"occurrence #{self.occ}", text.lower())
        self.assertNotIn("No scheduled occurrences", text)
        self.assertNotIn("coverage", text.lower())
        self.assertNotIn("total", text.lower())
