"""Semester-scoped timetable rules, calendar exceptions, and scheduled occurrences.

This module stores planned calendar objects only. It never creates attendance rows.
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from pulsecli.academics import find_semester
from pulsecli.attendance import find_subject
from pulsecli.timetable_validation import (
    parse_date_input, parse_iso_date, rules_fingerprint, rules_snapshot_json,
    semester_date_range,
    validate_rule_interval, validate_scheduled_date, validate_time_range,
    validate_weekday,
)


def _active_identity_conflicts(
    connection: sqlite3.Connection, *, semester_id: int, subject_id: int,
    kind: str, scheduled_on: str, starts_at: str, ends_at: str,
    exclude_id: int | None = None,
) -> list[int]:
    """Find active rows representing the same physical scheduled session."""
    sql = """SELECT id FROM scheduled_sessions
             WHERE semester_id=? AND subject_id=? AND kind=? AND scheduled_on=?
               AND starts_at=? AND ends_at=? AND status='scheduled'"""
    params: list[Any] = [semester_id, subject_id, kind, scheduled_on, starts_at, ends_at]
    if exclude_id is not None:
        sql += " AND id<>?"
        params.append(exclude_id)
    return [int(row[0]) for row in connection.execute(sql + " ORDER BY id", params)]


def _assert_no_active_identity_conflict(
    connection: sqlite3.Connection, *, semester_id: int, subject_id: int,
    kind: str, scheduled_on: str, starts_at: str, ends_at: str,
    exclude_id: int | None = None,
) -> None:
    ids = _active_identity_conflicts(
        connection, semester_id=semester_id, subject_id=subject_id, kind=kind,
        scheduled_on=scheduled_on, starts_at=starts_at, ends_at=ends_at,
        exclude_id=exclude_id,
    )
    if ids:
        formatted = ", ".join(f"#{item}" for item in ids)
        raise ValueError(
            "An identical active physical session already exists as occurrence(s) "
            f"{formatted}; cancel or explicitly resolve the existing occurrence before proceeding."
        )


def _refresh_identity_quarantine(
    connection: sqlite3.Connection, *, semester_id: int, subject_id: int,
    kind: str, scheduled_on: str, starts_at: str, ends_at: str,
) -> None:
    """After an explicit cancellation, dequarantine a sole surviving candidate."""
    rows = connection.execute(
        """SELECT id FROM scheduled_sessions WHERE semester_id=? AND subject_id=? AND kind=?
           AND scheduled_on=? AND starts_at=? AND ends_at=? AND status='scheduled' ORDER BY id""",
        (semester_id, subject_id, kind, scheduled_on, starts_at, ends_at),
    ).fetchall()
    if len(rows) <= 1:
        for row in rows:
            connection.execute("UPDATE scheduled_sessions SET identity_conflict=0 WHERE id=?", (int(row[0]),))
    else:
        connection.execute(
            """UPDATE scheduled_sessions SET identity_conflict=1 WHERE semester_id=? AND subject_id=? AND kind=?
               AND scheduled_on=? AND starts_at=? AND ends_at=? AND status='scheduled'""",
            (semester_id, subject_id, kind, scheduled_on, starts_at, ends_at),
        )


def _text(value: str | None, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    cleaned = value.strip()
    return cleaned or None


def _semester_id_for_subject(connection: sqlite3.Connection, subject_name: str, semester_id: int | None) -> tuple[sqlite3.Row, int]:
    subject = find_subject(connection, subject_name)
    assigned = int(subject["semester_id"]) if subject["semester_id"] is not None else None
    selected = int(semester_id) if semester_id is not None else assigned
    if selected is None:
        raise ValueError("Assign the subject to a dated semester before adding timetable sessions.")
    if assigned != selected:
        raise ValueError("The selected semester must match the subject's current semester assignment.")
    return subject, selected


def _rule_overlap_warnings(
    connection: sqlite3.Connection, semester_id: int, weekday: int,
    starts_at: str, ends_at: str, active_from: str, active_through: str,
    exclude_rule_id: int | None = None,
) -> list[str]:
    params: list[Any] = [semester_id, weekday, ends_at, starts_at, active_through, active_from]
    exclude = ""
    if exclude_rule_id is not None:
        exclude = " AND r.id<>?"
        params.append(exclude_rule_id)
    rows = connection.execute(
        f"""SELECT r.id,s.name,r.starts_at,r.ends_at FROM timetable_rules r
            JOIN subjects s ON s.id=r.subject_id
            WHERE r.semester_id=? AND r.weekday=? AND r.is_enabled=1
              AND r.starts_at<? AND r.ends_at>?
              AND r.active_from<=? AND r.active_through>=? {exclude}
            ORDER BY r.id""",
        params,
    ).fetchall()
    return [
        f"Overlaps timetable rule #{row['id']} ({row['name']} {row['starts_at']}–{row['ends_at']})."
        for row in rows
    ]


def add_rule(
    connection: sqlite3.Connection, subject_name: str, *, weekday: int,
    starts_at: str, ends_at: str, kind: str = "class",
    semester_id: int | None = None, active_from: date | str | None = None,
    active_through: date | str | None = None, room: str | None = None,
    note: str | None = None,
) -> tuple[int, list[str]]:
    subject, sid = _semester_id_for_subject(connection, subject_name, semester_id)
    first, last = semester_date_range(connection, sid)
    day = validate_weekday(weekday)
    start, end = validate_time_range(starts_at, ends_at)
    normalized_kind = kind.strip().casefold() if isinstance(kind, str) else ""
    if normalized_kind not in {"class", "lab"}:
        raise ValueError("Session kind must be 'class' or 'lab'.")
    active_start, active_end = validate_rule_interval(
        connection, sid,
        active_from if active_from is not None else first,
        active_through if active_through is not None else last,
    )
    clean_room = _text(room, "Room")
    clean_note = _text(note, "Note")
    warnings = _rule_overlap_warnings(connection, sid, day, start, end, active_start, active_end)
    try:
        cursor = connection.execute(
            """INSERT INTO timetable_rules
               (semester_id,subject_id,weekday,starts_at,ends_at,kind,active_from,active_through,room,note)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (sid, int(subject["id"]), day, start, end, normalized_kind,
             active_start, active_end, clean_room, clean_note),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("An exact timetable rule already exists for this semester, subject, weekday, time and kind.") from exc
    return int(cursor.lastrowid), warnings


def list_rules(connection: sqlite3.Connection, semester_id: int | None = None) -> list[sqlite3.Row]:
    where = "WHERE r.semester_id=?" if semester_id is not None else ""
    params = (semester_id,) if semester_id is not None else ()
    return connection.execute(
        f"""SELECT r.*,s.name AS subject_name,sem.name AS semester_name
            FROM timetable_rules r JOIN subjects s ON s.id=r.subject_id
            JOIN semesters sem ON sem.id=r.semester_id {where}
            ORDER BY r.semester_id,r.weekday,r.starts_at,r.id""", params,
    ).fetchall()


def edit_rule(
    connection: sqlite3.Connection, rule_id: int, *, weekday: int | None = None,
    starts_at: str | None = None, ends_at: str | None = None, kind: str | None = None,
    active_from: date | str | None = None, active_through: date | str | None = None,
    room: str | None = None, note: str | None = None,
) -> tuple[int, list[str]]:
    row = connection.execute("SELECT * FROM timetable_rules WHERE id=?", (rule_id,)).fetchone()
    if row is None:
        raise ValueError(f"Timetable rule #{rule_id} was not found.")
    if connection.execute("SELECT 1 FROM scheduled_sessions WHERE rule_id=? LIMIT 1", (rule_id,)).fetchone():
        raise ValueError(
            f"Timetable rule #{rule_id} already has materialized occurrences. Rule edits are frozen; manage future occurrence IDs explicitly or add a new rule after reviewing generation coverage."
        )
    day = validate_weekday(weekday if weekday is not None else row["weekday"])
    start, end = validate_time_range(
        starts_at if starts_at is not None else row["starts_at"],
        ends_at if ends_at is not None else row["ends_at"],
    )
    normalized_kind = kind.strip().casefold() if isinstance(kind, str) else str(row["kind"])
    if normalized_kind not in {"class", "lab"}:
        raise ValueError("Session kind must be 'class' or 'lab'.")
    first, last = semester_date_range(connection, int(row["semester_id"]))
    active_start, active_end = validate_rule_interval(
        connection, int(row["semester_id"]),
        active_from if active_from is not None else row["active_from"],
        active_through if active_through is not None else row["active_through"],
    )
    clean_room = _text(room, "Room") if room is not None else row["room"]
    clean_note = _text(note, "Note") if note is not None else row["note"]
    warnings = _rule_overlap_warnings(
        connection, int(row["semester_id"]), day, start, end, active_start, active_end, rule_id
    )
    try:
        connection.execute(
            """UPDATE timetable_rules SET weekday=?,starts_at=?,ends_at=?,kind=?,active_from=?,
               active_through=?,room=?,note=?,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
            (day, start, end, normalized_kind, active_start, active_end, clean_room, clean_note, rule_id),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("The edited rule duplicates an existing weekly rule.") from exc
    return int(rule_id), warnings


def disable_rule(connection: sqlite3.Connection, rule_id: int) -> None:
    row = connection.execute("SELECT is_enabled FROM timetable_rules WHERE id=?", (rule_id,)).fetchone()
    if row is None:
        raise ValueError(f"Timetable rule #{rule_id} was not found.")
    if not row["is_enabled"]:
        raise ValueError(f"Timetable rule #{rule_id} is already disabled.")
    if connection.execute("SELECT 1 FROM scheduled_sessions WHERE rule_id=? LIMIT 1", (rule_id,)).fetchone():
        raise ValueError(
            f"Timetable rule #{rule_id} already has materialized occurrences. Cancel individual future occurrences instead of changing the recurring rule."
        )
    connection.execute(
        "UPDATE timetable_rules SET is_enabled=0,updated_at=CURRENT_TIMESTAMP WHERE id=?", (rule_id,)
    )



def enable_rule(connection: sqlite3.Connection, rule_id: int) -> None:
    """Enable a rule that has no already-materialized occurrences.

    The generation fingerprint changes, so any earlier coverage becomes stale
    until the whole semester is generated again.
    """
    row = connection.execute("SELECT is_enabled FROM timetable_rules WHERE id=?", (rule_id,)).fetchone()
    if row is None:
        raise ValueError(f"Timetable rule #{rule_id} was not found.")
    if row["is_enabled"]:
        raise ValueError(f"Timetable rule #{rule_id} is already enabled.")
    if connection.execute("SELECT 1 FROM scheduled_sessions WHERE rule_id=? LIMIT 1", (rule_id,)).fetchone():
        raise ValueError(
            f"Timetable rule #{rule_id} has materialized occurrences. Resolve those occurrence IDs before enabling the rule."
        )
    connection.execute(
        "UPDATE timetable_rules SET is_enabled=1,updated_at=CURRENT_TIMESTAMP WHERE id=?", (rule_id,)
    )

def generate_timetable(connection: sqlite3.Connection, semester_id: int) -> dict[str, int | str]:
    """Materialize the entire inclusive semester range in one savepoint."""
    starts, ends = semester_date_range(connection, semester_id)
    rules = connection.execute(
        "SELECT * FROM timetable_rules WHERE semester_id=? AND is_enabled=1 ORDER BY id", (semester_id,)
    ).fetchall()
    for rule in rules:
        subject = connection.execute("SELECT semester_id FROM subjects WHERE id=?", (rule["subject_id"],)).fetchone()
        if subject is None or subject["semester_id"] is None or int(subject["semester_id"]) != semester_id:
            raise ValueError(f"Timetable rule #{rule['id']} no longer matches its subject's semester assignment.")
        validate_weekday(rule["weekday"])
        validate_time_range(rule["starts_at"], rule["ends_at"])
        validate_rule_interval(connection, semester_id, rule["active_from"], rule["active_through"])
    holidays = {
        str(row[0]) for row in connection.execute(
            "SELECT holiday_on FROM timetable_holidays WHERE semester_id=?", (semester_id,)
        )
    }
    inserted = 0
    savepoint = "pulse_generate_timetable"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        for rule in rules:
            first = max(starts, parse_iso_date(rule["active_from"], "Rule active-from"))
            last = min(ends, parse_iso_date(rule["active_through"], "Rule active-through"))
            day = first + timedelta(days=(int(rule["weekday"]) - first.isoweekday()) % 7)
            while day <= last:
                key = day.isoformat()
                is_holiday = key in holidays
                existing_same = connection.execute(
                    "SELECT id FROM scheduled_sessions WHERE rule_id=? AND recurrence_date=?",
                    (int(rule["id"]), key),
                ).fetchone()
                # If this recurrence identity already exists, generation is a
                # no-op for it even when the historical row is cancelled. Do
                # not recreate a cancelled occurrence or collide with the sole
                # surviving, explicitly reconciled candidate representing it.
                if not is_holiday and existing_same is None:
                    conflicts = _active_identity_conflicts(
                        connection, semester_id=semester_id, subject_id=int(rule["subject_id"]),
                        kind=str(rule["kind"]), scheduled_on=key, starts_at=str(rule["starts_at"]),
                        ends_at=str(rule["ends_at"]),
                    )
                    if conflicts:
                        ids = ", ".join(f"#{item}" for item in conflicts)
                        raise ValueError(
                            f"Timetable generation conflict for rule #{int(rule['id'])} on {key}: "
                            f"an identical active physical session already exists as occurrence(s) {ids}. "
                            "Generation was rolled back; resolve the duplicate explicitly."
                        )
                cursor = connection.execute(
                    """INSERT INTO scheduled_sessions
                       (rule_id,recurrence_date,semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,
                        room,note,origin,status,cancellation_reason)
                       VALUES (?,?,?,?,?,?,?,?,?,?,'recurring',?,?)
                       ON CONFLICT(rule_id,recurrence_date) WHERE rule_id IS NOT NULL DO NOTHING""",
                    (int(rule["id"]), key, semester_id, int(rule["subject_id"]), str(rule["kind"]),
                     key, str(rule["starts_at"]), str(rule["ends_at"]), rule["room"], rule["note"],
                     "cancelled" if is_holiday else "scheduled", "holiday" if is_holiday else None),
                )
                inserted += max(0, cursor.rowcount)
                day += timedelta(days=7)
        fingerprint = rules_fingerprint(connection, semester_id)
        connection.execute(
            """INSERT INTO timetable_generation
               (semester_id,covered_from,covered_through,rules_fingerprint,generated_at,rules_snapshot)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(semester_id) DO UPDATE SET
                 covered_from=excluded.covered_from,covered_through=excluded.covered_through,
                 rules_fingerprint=excluded.rules_fingerprint,generated_at=excluded.generated_at,
                 rules_snapshot=excluded.rules_snapshot""",
            (semester_id, starts.isoformat(), ends.isoformat(), fingerprint,
             datetime.now().astimezone().isoformat(), rules_snapshot_json(connection, semester_id)),
        )
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except Exception:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    total = int(connection.execute(
        "SELECT COUNT(*) FROM scheduled_sessions WHERE semester_id=?", (semester_id,)
    ).fetchone()[0])
    return {"inserted": inserted, "total": total, "covered_from": starts.isoformat(), "covered_through": ends.isoformat()}


def add_holiday(connection: sqlite3.Connection, semester_id: int, holiday_on: date | str, label: str = "") -> tuple[int, list[int]]:
    key = validate_scheduled_date(connection, semester_id, holiday_on)
    clean_label = label.strip() if isinstance(label, str) else None
    if clean_label is None:
        raise ValueError("Holiday label must be text.")
    linked = connection.execute(
        """SELECT ss.id FROM scheduled_sessions ss JOIN attendance a ON a.scheduled_session_id=ss.id
           WHERE ss.semester_id=? AND ss.scheduled_on=? ORDER BY ss.id""", (semester_id, key)
    ).fetchall()
    if linked:
        ids = ", ".join(f"#{int(row['id'])}" for row in linked)
        raise ValueError(f"Holiday conflicts with completed linked occurrence(s) {ids}. Correct or unlink attendance explicitly first.")
    savepoint = "pulse_add_holiday"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        cursor = connection.execute(
            "INSERT INTO timetable_holidays(semester_id,holiday_on,label) VALUES (?,?,?)",
            (semester_id, key, clean_label),
        )
        affected = [int(row[0]) for row in connection.execute(
            "SELECT id FROM scheduled_sessions WHERE semester_id=? AND scheduled_on=? AND status='scheduled' ORDER BY id",
            (semester_id, key),
        )]
        connection.execute(
            """UPDATE scheduled_sessions SET status='cancelled',cancellation_reason='holiday',
               updated_at=CURRENT_TIMESTAMP WHERE semester_id=? AND scheduled_on=? AND status='scheduled'""",
            (semester_id, key),
        )
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        return int(cursor.lastrowid), affected
    except sqlite3.IntegrityError as exc:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise ValueError(f"A holiday already exists on {key} for this semester.") from exc
    except Exception:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise


def list_holidays(connection: sqlite3.Connection, semester_id: int | None = None) -> list[sqlite3.Row]:
    where = "WHERE h.semester_id=?" if semester_id is not None else ""
    params = (semester_id,) if semester_id is not None else ()
    return connection.execute(
        f"""SELECT h.*,sem.name AS semester_name FROM timetable_holidays h
            JOIN semesters sem ON sem.id=h.semester_id {where}
            ORDER BY h.holiday_on,h.id""", params,
    ).fetchall()


def _get_session(connection: sqlite3.Connection, session_id: int) -> sqlite3.Row:
    if not isinstance(session_id, int) or isinstance(session_id, bool) or session_id < 1:
        raise ValueError("Scheduled-session ID must be a positive integer.")
    row = connection.execute("SELECT * FROM scheduled_sessions WHERE id=?", (session_id,)).fetchone()
    if row is None:
        raise ValueError(f"Scheduled session #{session_id} was not found.")
    return row


def cancel_session(connection: sqlite3.Connection, session_id: int, reason: str) -> None:
    row = _get_session(connection, session_id)
    if row["status"] != "scheduled":
        raise ValueError(f"Scheduled session #{session_id} is already cancelled.")
    if connection.execute("SELECT 1 FROM attendance WHERE scheduled_session_id=?", (session_id,)).fetchone():
        raise ValueError(f"Scheduled session #{session_id} has completed attendance linked; unlink or correct that record first.")
    clean_reason = reason.strip() if isinstance(reason, str) else ""
    if not clean_reason:
        raise ValueError("Cancellation reason cannot be empty.")
    if clean_reason.casefold() == "holiday":
        raise ValueError("Use 'timetable holiday add' to record a full-day holiday.")
    if clean_reason.casefold() == "rescheduled":
        raise ValueError("The reason 'rescheduled' is reserved for an occurrence with an explicit replacement.")
    connection.execute(
        "UPDATE scheduled_sessions SET status='cancelled',cancellation_reason=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (clean_reason, session_id),
    )
    _refresh_identity_quarantine(
        connection, semester_id=int(row["semester_id"]), subject_id=int(row["subject_id"]),
        kind=str(row["kind"]), scheduled_on=str(row["scheduled_on"]),
        starts_at=str(row["starts_at"]), ends_at=str(row["ends_at"]),
    )


def reschedule_session(
    connection: sqlite3.Connection, session_id: int, *, scheduled_on: date | str,
    starts_at: str, ends_at: str, reason: str = "rescheduled",
) -> int:
    original = _get_session(connection, session_id)
    if connection.execute("SELECT 1 FROM scheduled_sessions WHERE replaces_session_id=?", (session_id,)).fetchone():
        raise ValueError(f"Scheduled session #{session_id} already has a replacement.")
    if original["status"] != "scheduled":
        raise ValueError(f"Scheduled session #{session_id} is already cancelled.")
    if connection.execute("SELECT 1 FROM attendance WHERE scheduled_session_id=?", (session_id,)).fetchone():
        raise ValueError(f"Scheduled session #{session_id} has completed attendance linked and cannot be rescheduled.")
    day = validate_scheduled_date(connection, int(original["semester_id"]), scheduled_on)
    start, end = validate_time_range(starts_at, ends_at)
    if (day == str(original["scheduled_on"]) and start == str(original["starts_at"])
            and end == str(original["ends_at"])):
        raise ValueError("Replacement must change the date or time of the original occurrence.")
    holiday = connection.execute(
        "SELECT 1 FROM timetable_holidays WHERE semester_id=? AND holiday_on=?",
        (original["semester_id"], day),
    ).fetchone()
    if holiday:
        raise ValueError("Cannot reschedule an occurrence onto a recorded semester holiday.")
    _assert_no_active_identity_conflict(
        connection, semester_id=int(original["semester_id"]),
        subject_id=int(original["subject_id"]), kind=str(original["kind"]),
        scheduled_on=day, starts_at=start, ends_at=end,
    )
    clean_reason = reason.strip() if isinstance(reason, str) else ""
    if not clean_reason:
        raise ValueError("Reschedule reason cannot be empty.")
    savepoint = "pulse_reschedule_session"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        connection.execute(
            "UPDATE scheduled_sessions SET status='cancelled',cancellation_reason='rescheduled',updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (session_id,),
        )
        _refresh_identity_quarantine(
            connection, semester_id=int(original["semester_id"]),
            subject_id=int(original["subject_id"]), kind=str(original["kind"]),
            scheduled_on=str(original["scheduled_on"]),
            starts_at=str(original["starts_at"]), ends_at=str(original["ends_at"]),
        )
        cursor = connection.execute(
            """INSERT INTO scheduled_sessions
               (semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,room,note,origin,status,
                replaces_session_id,cancellation_reason)
               VALUES (?,?,?,?,?,?,?,?,'rescheduled','scheduled',?,NULL)""",
            (int(original["semester_id"]), int(original["subject_id"]), str(original["kind"]),
             day, start, end, original["room"], clean_reason, session_id),
        )
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        return int(cursor.lastrowid)
    except Exception:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise


def add_additional_session(
    connection: sqlite3.Connection, subject_name: str, *, scheduled_on: date | str,
    starts_at: str, ends_at: str, kind: str = "class", semester_id: int | None = None,
    room: str | None = None, note: str | None = None,
) -> int:
    subject, sid = _semester_id_for_subject(connection, subject_name, semester_id)
    day = validate_scheduled_date(connection, sid, scheduled_on)
    start, end = validate_time_range(starts_at, ends_at)
    normalized_kind = kind.strip().casefold() if isinstance(kind, str) else ""
    if normalized_kind not in {"class", "lab"}:
        raise ValueError("Session kind must be 'class' or 'lab'.")
    if connection.execute("SELECT 1 FROM timetable_holidays WHERE semester_id=? AND holiday_on=?", (sid, day)).fetchone():
        raise ValueError("Cannot add a scheduled session on a recorded semester holiday.")
    clean_room = _text(room, "Room")
    clean_note = _text(note, "Note")
    _assert_no_active_identity_conflict(
        connection, semester_id=sid, subject_id=int(subject["id"]),
        kind=normalized_kind, scheduled_on=day, starts_at=start, ends_at=end,
    )
    cursor = connection.execute(
        """INSERT INTO scheduled_sessions
           (semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,room,note,origin,status)
           VALUES (?,?,?,?,?,?,?,?,'additional','scheduled')""",
        (sid, int(subject["id"]), normalized_kind, day, start, end, clean_room, clean_note),
    )
    return int(cursor.lastrowid)


def scheduled_sessions(
    connection: sqlite3.Connection, *, semester_id: int | None = None,
    starts_on: date | str | None = None, ends_on: date | str | None = None,
    subject_id: int | None = None, kind: str | None = None,
) -> list[sqlite3.Row]:
    clauses: list[str] = []
    values: list[Any] = []
    if semester_id is not None:
        clauses.append("ss.semester_id=?"); values.append(semester_id)
    if starts_on is not None:
        clauses.append("ss.scheduled_on>=?"); values.append(parse_date_input(starts_on).isoformat())
    if ends_on is not None:
        clauses.append("ss.scheduled_on<=?"); values.append(parse_date_input(ends_on).isoformat())
    if subject_id is not None:
        clauses.append("ss.subject_id=?"); values.append(subject_id)
    if kind is not None:
        if kind not in {"class", "lab"}:
            raise ValueError("Session kind must be 'class' or 'lab'.")
        clauses.append("ss.kind=?"); values.append(kind)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    return connection.execute(
        f"""SELECT ss.*,s.name AS subject_name,sem.name AS semester_name,
                  a.id AS attendance_id,a.status AS attendance_status
           FROM scheduled_sessions ss JOIN subjects s ON s.id=ss.subject_id
           JOIN semesters sem ON sem.id=ss.semester_id
           LEFT JOIN attendance a ON a.scheduled_session_id=ss.id
           {where} ORDER BY ss.scheduled_on,ss.starts_at,ss.id""", values,
    ).fetchall()


def get_generation_status(
    connection: sqlite3.Connection, semester_id: int, *,
    subject_id: int | None = None, kind: str | None = None,
) -> tuple[bool, str]:
    """Verify whole-semester coverage only for the requested rule scope."""
    import json

    row = connection.execute(
        "SELECT covered_from,covered_through,rules_fingerprint,rules_snapshot "
        "FROM timetable_generation WHERE semester_id=?",
        (semester_id,),
    ).fetchone()
    if row is None:
        return False, "Timetable has not been generated for this semester. Run 'pulse timetable generate'."
    try:
        starts, ends = semester_date_range(connection, semester_id)
    except ValueError as exc:
        return False, str(exc)
    if str(row["covered_from"]) != starts.isoformat() or str(row["covered_through"]) != ends.isoformat():
        return False, "Timetable generation is stale because semester dates changed; regenerate the full semester."
    if row["rules_snapshot"] is None:
        return False, "Timetable coverage cannot be scoped safely from the older generation metadata; regenerate the full semester."
    try:
        previous = json.loads(str(row["rules_snapshot"]))
    except (TypeError, ValueError):
        return False, "Timetable generation rule snapshot is invalid; regenerate the full semester."
    if not isinstance(previous, list):
        return False, "Timetable generation rule snapshot is invalid; regenerate the full semester."

    columns = [
        "id", "semester_id", "subject_id", "weekday", "starts_at", "ends_at", "kind",
        "active_from", "active_through", "room", "note", "is_enabled",
    ]
    try:
        old_rows = [tuple(item) for item in previous]
        if any(len(item) != len(columns) for item in old_rows):
            raise ValueError("snapshot row shape")
        current_rows = [tuple(r) for r in connection.execute(
            """SELECT id,semester_id,subject_id,weekday,starts_at,ends_at,kind,
                      active_from,active_through,room,note,is_enabled
               FROM timetable_rules WHERE semester_id=? ORDER BY id""",
            (semester_id,),
        ).fetchall()]
    except (TypeError, ValueError) as exc:
        return False, "Timetable generation rule snapshot is invalid; regenerate the full semester."

    def in_scope(item: tuple[Any, ...]) -> bool:
        if subject_id is not None and int(item[2]) != subject_id:
            return False
        if kind is not None and str(item[6]) != kind:
            return False
        return True

    old_scope = [item for item in old_rows if in_scope(item)]
    current_scope = [item for item in current_rows if in_scope(item)]
    if old_scope != current_scope:
        scope_name = "overall" if subject_id is None and kind is None else ", ".join(
            item for item in (f"subject #{subject_id}" if subject_id is not None else None, kind) if item
        )
        return False, f"Timetable generation is stale for {scope_name}; regenerate the full semester before forecasting this scope."

    try:
        for rule in current_scope:
            if not int(rule[11]):
                continue
            rid = int(rule[0])
            first = max(starts, parse_iso_date(rule[7], "Rule active-from"))
            last = min(ends, parse_iso_date(rule[8], "Rule active-through"))
            day = first + timedelta(days=(int(rule[3]) - first.isoweekday()) % 7)
            while day <= last:
                found = connection.execute(
                    "SELECT 1 FROM scheduled_sessions WHERE rule_id=? AND recurrence_date=?",
                    (rid, day.isoformat()),
                ).fetchone()
                if found is None:
                    return False, (
                        f"Timetable generation is incomplete: rule #{rid} is missing "
                        f"the occurrence for {day.isoformat()}; regenerate the full semester."
                    )
                day += timedelta(days=7)
    except (ValueError, TypeError, OverflowError) as exc:
        return False, f"Timetable generation cannot be verified because a recurrence rule is invalid: {exc}"
    return True, ""

