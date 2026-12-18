"""Strict, timezone-free timetable input validation for the host-local calendar."""
from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, time

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def parse_iso_date(value: object, label: str = "Date") -> date:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise ValueError(f"{label} must use canonical YYYY-MM-DD format.")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid calendar date: {value!r}.") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{label} must use canonical YYYY-MM-DD format.")
    return parsed


def parse_date_input(value: date | str, label: str = "Date") -> date:
    if isinstance(value, datetime):
        raise ValueError(f"{label} must be a calendar date, not a datetime.")
    if isinstance(value, date):
        return value
    return parse_iso_date(value, label)


def parse_hhmm(value: object, label: str = "Time") -> time:
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        raise ValueError(f"{label} must use canonical 24-hour HH:MM format (for example, 09:05).")
    hour, minute = (int(part) for part in value.split(":"))
    return time(hour, minute)


def validate_time_range(starts_at: object, ends_at: object) -> tuple[str, str]:
    start = parse_hhmm(starts_at, "Start time")
    end = parse_hhmm(ends_at, "End time")
    if start >= end:
        raise ValueError("Session end time must be later than start time; overnight sessions are not supported.")
    return start.strftime("%H:%M"), end.strftime("%H:%M")


def validate_weekday(weekday: object) -> int:
    if not isinstance(weekday, int) or isinstance(weekday, bool) or not 1 <= weekday <= 7:
        raise ValueError("Weekday must be an ISO integer from 1 (Monday) through 7 (Sunday).")
    return weekday


def semester_date_range(connection: sqlite3.Connection, semester_id: int) -> tuple[date, date]:
    row = connection.execute(
        "SELECT starts_on,ends_on FROM semesters WHERE id=?", (semester_id,)
    ).fetchone()
    if row is None:
        raise ValueError(f"Semester ID {semester_id} was not found.")
    if row["starts_on"] is None or row["ends_on"] is None:
        raise ValueError("Timetable operations require both semester start and end dates.")
    starts = parse_iso_date(row["starts_on"], "Semester start date")
    ends = parse_iso_date(row["ends_on"], "Semester end date")
    if starts > ends:
        raise ValueError("Semester start date cannot be after its end date.")
    return starts, ends


def validate_rule_interval(
    connection: sqlite3.Connection, semester_id: int, active_from: date | str,
    active_through: date | str,
) -> tuple[str, str]:
    starts, ends = semester_date_range(connection, semester_id)
    first = parse_date_input(active_from, "Rule active-from date")
    last = parse_date_input(active_through, "Rule active-through date")
    if first > last:
        raise ValueError("Rule active-from date cannot be after active-through date.")
    if first < starts or last > ends:
        raise ValueError("Timetable rule dates must remain within the inclusive semester date range.")
    return first.isoformat(), last.isoformat()


def validate_scheduled_date(connection: sqlite3.Connection, semester_id: int, value: date | str) -> str:
    starts, ends = semester_date_range(connection, semester_id)
    scheduled = parse_date_input(value, "Scheduled date")
    if not starts <= scheduled <= ends:
        raise ValueError("Scheduled date must fall within the inclusive semester date range.")
    return scheduled.isoformat()


def rules_snapshot_json(connection: sqlite3.Connection, semester_id: int) -> str:
    """Canonical serialized snapshot of all rule fields affecting generation."""
    import json

    rows = connection.execute(
        """SELECT id,semester_id,subject_id,weekday,starts_at,ends_at,kind,
                  active_from,active_through,room,note,is_enabled
           FROM timetable_rules WHERE semester_id=? ORDER BY id""",
        (semester_id,),
    ).fetchall()
    payload = [tuple(row) for row in rows]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)


def rules_fingerprint(connection: sqlite3.Connection, semester_id: int) -> str:
    """Stable digest of all rule fields that affect complete schedule generation."""
    import hashlib
    encoded = rules_snapshot_json(connection, semester_id).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_attendance_semester_date(
    connection: sqlite3.Connection, semester_id: int | None, value: date | str,
) -> date:
    """Validate a new/corrected attendance date against its recorded semester snapshot.

    Undated semesters (either boundary is absent) retain M01's date behavior.
    The subject's current assignment is deliberately not consulted here.
    """
    parsed = parse_date_input(value, "Attendance date")
    if semester_id is None:
        return parsed
    row = connection.execute(
        "SELECT starts_on,ends_on FROM semesters WHERE id=?", (semester_id,)
    ).fetchone()
    if row is None:
        raise ValueError(f"Attendance record references missing semester #{semester_id}.")
    if row["starts_on"] is None or row["ends_on"] is None:
        return parsed
    first = parse_iso_date(row["starts_on"], "Semester start date")
    last = parse_iso_date(row["ends_on"], "Semester end date")
    if not first <= parsed <= last:
        raise ValueError(
            f"Attendance date {parsed.isoformat()} falls outside the recorded semester "
            f"boundaries {first.isoformat()} through {last.isoformat()}."
        )
    return parsed


def attendance_date_within_semester(
    connection: sqlite3.Connection, semester_id: int, value: object,
) -> bool:
    """Return False only when a canonical date contradicts known semester bounds."""
    row = connection.execute(
        "SELECT starts_on,ends_on FROM semesters WHERE id=?", (semester_id,)
    ).fetchone()
    if row is None:
        return False
    parsed = parse_iso_date(value, "Attendance date")
    if row["starts_on"] is None or row["ends_on"] is None:
        return True
    first = parse_iso_date(row["starts_on"], "Semester start date")
    last = parse_iso_date(row["ends_on"], "Semester end date")
    return first <= parsed <= last


def is_unambiguous_active_occurrence(row: sqlite3.Row | None) -> bool:
    """Return whether a scheduled occurrence is safe for new trusted links.

    Schema-v5 duplicate candidates remain preserved for audit, but an active
    candidate carrying ``identity_conflict=1`` is not a trustworthy target
    until the user resolves the duplicate group.
    """
    if row is None:
        return False
    try:
        marker = row["identity_conflict"]
        return (row["status"] == "scheduled" and isinstance(marker, int)
                and not isinstance(marker, bool) and marker == 0)
    except (KeyError, IndexError, TypeError):
        return False
