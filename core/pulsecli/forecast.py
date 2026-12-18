"""Pure integer attendance projections and read-only semester forecast assembly."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from pulsecli.attendance import calculate_safety
from pulsecli.attendance_trust import assess_attendance_link_trust
from pulsecli.attendance_dates import parse_canonical_attendance_date
from pulsecli.timetable import get_generation_status
from pulsecli.timetable_validation import (
    parse_iso_date, attendance_date_within_semester, is_unambiguous_active_occurrence,
)


@dataclass(frozen=True)
class ForecastMath:
    attended: int
    completed: int
    remaining: int
    target: int
    required_future_attended: int | None
    reachable: bool | None
    maximum_absence_buffer: int | None
    maximum_possible_attended: int
    maximum_possible_total: int
    no_data: bool = False


@dataclass(frozen=True)
class ScenarioMath:
    attended: int
    completed: int
    modeled_attended: int
    modeled_skipped: int
    target: int
    projected_attended: int
    projected_total: int
    meets_target: bool | None
    partial: bool
    unmodeled_remaining: int
    no_data: bool = False


@dataclass
class ForecastResult:
    semester_id: int
    subject_id: int | None
    kind: str | None
    as_of: date
    attended: int
    completed: int
    remaining: int
    math: ForecastMath
    definitive: bool
    review_reasons: list[str] = field(default_factory=list)
    review_ids: dict[str, list[int]] = field(default_factory=dict)
    current_recovery_attends: int | None = None


def _whole_nonnegative(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{label} must be a non-negative whole integer.")
    return value


def _target(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 99:
        raise ValueError("Planning target must be a whole percentage from 1 to 99.")
    return value


def calculate_forecast(attended: int, completed: int, remaining: int, target: int) -> ForecastMath:
    """Calculate the semester-end threshold with exact integer arithmetic.

    required = max(0, ceil((p * (T + N) - 100 * A) / 100))
    """
    a = _whole_nonnegative(attended, "Attended count")
    t = _whole_nonnegative(completed, "Completed count")
    n = _whole_nonnegative(remaining, "Remaining scheduled count")
    p = _target(target)
    if a > t:
        raise ValueError("Attended count cannot exceed trusted completed sessions.")
    final_total = t + n
    if final_total == 0:
        return ForecastMath(a, t, n, p, None, None, None, a + n, final_total, True)
    numerator = p * final_total - 100 * a
    required = max(0, (numerator + 99) // 100) if numerator > 0 else 0
    reachable = required <= n
    absence_buffer = n - required if reachable else None
    return ForecastMath(a, t, n, p, required, reachable, absence_buffer, a + n, final_total, False)


def calculate_scenario(
    attended: int, completed: int, remaining: int, target: int,
    future_attended: int, future_skipped: int,
) -> ScenarioMath:
    """Evaluate an explicitly modeled subset; unmodeled sessions remain excluded."""
    a = _whole_nonnegative(attended, "Attended count")
    t = _whole_nonnegative(completed, "Completed count")
    n = _whole_nonnegative(remaining, "Remaining scheduled count")
    p = _target(target)
    fa = _whole_nonnegative(future_attended, "Hypothetical attended count")
    fs = _whole_nonnegative(future_skipped, "Hypothetical skipped count")
    if a > t:
        raise ValueError("Attended count cannot exceed trusted completed sessions.")
    modeled = fa + fs
    if modeled > n:
        raise ValueError("Hypothetical outcomes cannot exceed eligible remaining scheduled sessions.")
    total = t + modeled
    projected_attended = a + fa
    if total == 0:
        meets: bool | None = None
        no_data = True
    else:
        meets = projected_attended * 100 >= p * total
        no_data = False
    return ScenarioMath(
        a, t, fa, fs, p, projected_attended, total, meets,
        modeled < n, n - modeled, no_data,
    )


def _append_id(groups: dict[str, list[int]], key: str, value: int) -> None:
    groups.setdefault(key, []).append(value)


def build_forecast(
    connection: sqlite3.Connection, semester_id: int, *, target: int = 85,
    today: date | None = None, subject_id: int | None = None,
    kind: str | None = None,
) -> ForecastResult:
    """Assemble one current-date forecast without writing to SQLite."""
    p = _target(target)
    as_of = today if today is not None else date.today()
    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        raise ValueError("Forecast reference date must be a calendar date.")
    if kind not in (None, "class", "lab"):
        raise ValueError("Forecast kind must be class, lab, or None for overall.")
    semester = connection.execute("SELECT id,starts_on,ends_on FROM semesters WHERE id=?", (semester_id,)).fetchone()
    if semester is None:
        raise ValueError(f"Semester ID {semester_id} was not found.")
    current_subjects = {
        int(row[0]) for row in connection.execute("SELECT id FROM subjects WHERE semester_id=?", (semester_id,))
    }
    if subject_id is not None:
        subject = connection.execute("SELECT id FROM subjects WHERE id=?", (subject_id,)).fetchone()
        if subject is None:
            raise ValueError(f"Subject ID {subject_id} was not found.")
        has_semester_history = connection.execute(
            "SELECT 1 FROM attendance WHERE subject_id=? AND semester_id=? LIMIT 1",
            (subject_id, semester_id),
        ).fetchone()
        if subject_id not in current_subjects and has_semester_history is None:
            raise ValueError("Selected subject has neither a current-semester assignment nor attendance snapshots for this semester.")

    clauses = ["(a.semester_id=? OR (a.semester_id IS NULL AND s.semester_id=?))"]
    params: list[Any] = [semester_id, semester_id]
    if subject_id is not None:
        clauses.append("a.subject_id=?"); params.append(subject_id)
    if kind is not None:
        # Include a mismatched linked row when either its recorded category or
        # the scheduled occurrence category matches the requested scope. This
        # prevents a bad link from escaping review merely because its kind was
        # corrupted or edited to the opposite category.
        clauses.append("(a.kind=? OR (a.scheduled_session_id IS NOT NULL AND EXISTS (SELECT 1 FROM scheduled_sessions ssq WHERE ssq.id=a.scheduled_session_id AND ssq.kind=?)))")
        params.extend((kind, kind))
    attendance_rows = connection.execute(
        f"""SELECT a.id,a.subject_id,a.semester_id,a.kind,a.status,a.occurred_on,
                  a.session_number,a.scheduled_session_id,s.semester_id AS current_subject_semester
           FROM attendance a JOIN subjects s ON s.id=a.subject_id
           WHERE {' AND '.join(clauses)} ORDER BY a.id""", params,
    ).fetchall()

    review_ids: dict[str, list[int]] = {}
    trusted_attended = 0
    trusted_total = 0
    linked_session_ids: set[int] = set()
    for row in attendance_rows:
        rid = int(row["id"])
        if row["semester_id"] is None:
            _append_id(review_ids, "unknown_semester", rid)
        parsed = parse_canonical_attendance_date(row["occurred_on"], allow_future=True)
        if parsed is None:
            _append_id(review_ids, "invalid_attendance", rid)
        elif parsed > as_of:
            _append_id(review_ids, "future_attendance", rid)
        if row["session_number"] is None:
            _append_id(review_ids, "unresolved_attendance", rid)
        in_semester = True
        if row["semester_id"] is not None and parsed is not None:
            try:
                in_semester = attendance_date_within_semester(
                    connection, int(row["semester_id"]), row["occurred_on"]
                )
            except ValueError:
                in_semester = False
            if not in_semester:
                _append_id(review_ids, "out_of_semester_attendance", rid)
        link_trust = assess_attendance_link_trust(connection, row)
        if link_trust.occurrence_id is not None:
            schedule_id = link_trust.occurrence_id
            linked_session_ids.add(schedule_id)
            if link_trust.ambiguous:
                _append_id(review_ids, "ambiguous_linked_attendance", rid)
                _append_id(review_ids, "ambiguous_linked_occurrences", schedule_id)
            if link_trust.inconsistent:
                _append_id(review_ids, "inconsistent_attendance_links", rid)
                _append_id(review_ids, "inconsistent_occurrences", schedule_id)
        if (row["semester_id"] is not None and parsed is not None and parsed <= as_of
                and in_semester and row["session_number"] is not None
                and row["status"] in ("attended", "skipped")
                and link_trust.trusted):
            trusted_total += 1
            trusted_attended += int(row["status"] == "attended")

    session_clauses = ["semester_id=?"]
    session_params: list[Any] = [semester_id]
    if subject_id is not None:
        session_clauses.append("subject_id=?"); session_params.append(subject_id)
    if kind is not None:
        session_clauses.append("kind=?"); session_params.append(kind)
    sessions = connection.execute(
        f"SELECT id,scheduled_on,status,identity_conflict FROM scheduled_sessions WHERE {' AND '.join(session_clauses)} ORDER BY scheduled_on,id",
        session_params,
    ).fetchall()
    remaining = 0
    for session in sessions:
        occurrence_id = int(session["id"])
        # Historical quarantine markers remain as provenance on cancelled rows.
        # Only active candidates can represent an unresolved physical ambiguity.
        if session["status"] == "cancelled":
            continue
        if int(session["identity_conflict"]):
            _append_id(review_ids, "duplicate_schedule_identity", occurrence_id)
            continue
        if occurrence_id in linked_session_ids:
            continue
        try:
            day = parse_iso_date(session["scheduled_on"], "Scheduled occurrence date")
        except ValueError:
            _append_id(review_ids, "invalid_occurrences", occurrence_id)
            continue
        if day < as_of:
            _append_id(review_ids, "past_unlinked_occurrences", occurrence_id)
        elif day == as_of:
            _append_id(review_ids, "pending_today_occurrences", occurrence_id)
        else:
            remaining += 1

    coverage_ok, coverage_reason = get_generation_status(
        connection, semester_id, subject_id=subject_id, kind=kind
    )
    if not coverage_ok:
        review_ids.setdefault("incomplete_coverage", [])
        # This state is represented by a reason rather than a fabricated numeric ID.
    reason_labels = {
        "invalid_attendance": "invalid historical attendance date(s)",
        "future_attendance": "future-dated attendance record(s)",
        "out_of_semester_attendance": "attendance dates outside their recorded semester boundaries",
        "unresolved_attendance": "unresolved attendance identities",
        "duplicate_schedule_identity": "active scheduled occurrences with ambiguous duplicate physical identities",
        "ambiguous_linked_attendance": "historical attendance linked to quarantined scheduled occurrences",
        "ambiguous_linked_occurrences": "quarantined scheduled occurrences linked to attendance",
        "unknown_semester": "attendance records with unknown semester membership",
        "past_unlinked_occurrences": "past scheduled occurrences without recorded outcomes",
        "pending_today_occurrences": "same-day scheduled occurrences still pending",
        "inconsistent_attendance_links": "attendance-to-schedule links requiring correction",
        "invalid_occurrences": "scheduled occurrences with invalid dates",
        "inconsistent_occurrences": "scheduled occurrences with inconsistent links",
    }
    reasons = [reason_labels[key] for key in reason_labels if review_ids.get(key)]
    if not coverage_ok:
        reasons.append(coverage_reason)
    definitive = not reasons
    math = calculate_forecast(trusted_attended, trusted_total, remaining, p)
    safety = calculate_safety(trusted_attended, trusted_total, p)
    return ForecastResult(
        semester_id, subject_id, kind, as_of, trusted_attended, trusted_total,
        remaining, math, definitive, reasons, review_ids,
        safety.consecutive_attends_needed,
    )
