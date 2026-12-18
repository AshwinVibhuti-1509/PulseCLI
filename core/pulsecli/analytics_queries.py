"""Coordinated, read-only M03 database snapshots and trust classification."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone
from typing import Any

from pulsecli.attendance_dates import parse_canonical_attendance_date
from pulsecli.attendance_trust import assess_attendance_link_trust
from pulsecli.study_validation import measured_study_row_valid


def _canonical_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed.isoformat() == value else None


def _study_reference_for_row(row: dict[str, Any], reference: datetime) -> datetime:
    raw = row.get("started_at")
    if not raw:
        return reference.astimezone().replace(tzinfo=None) if reference.tzinfo else reference
    try:
        start = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError, OverflowError):
        return reference
    if start.tzinfo is None:
        return reference.astimezone().replace(tzinfo=None) if reference.tzinfo else reference
    if reference.tzinfo is None:
        return reference.replace(tzinfo=start.tzinfo)
    return reference.astimezone(start.tzinfo)


def _attendance_decision(
    connection: sqlite3.Connection,
    row: dict[str, Any],
    semester: dict[str, Any],
    *,
    as_of: date,
) -> dict[str, Any]:
    reasons: list[str] = []
    parsed = parse_canonical_attendance_date(row.get("occurred_on"), allow_future=True, today=as_of)
    if parsed is None:
        reasons.append("invalid_calendar_date")
    elif parsed > as_of:
        reasons.append("future_completed_attendance")

    if row.get("semester_id") is None:
        reasons.append("unknown_semester_membership")
    elif int(row["semester_id"]) != int(semester["id"]):
        reasons.append("different_historical_semester_snapshot")

    if row.get("session_number") is None:
        reasons.append("unresolved_attendance_identity")
    else:
        value = row.get("session_number")
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            reasons.append("invalid_attendance_identity")

    if row.get("status") not in {"attended", "skipped"}:
        reasons.append("invalid_attendance_status")
    if row.get("kind") not in {"class", "lab"}:
        reasons.append("invalid_attendance_kind")

    if semester.get("starts_on") is not None and semester.get("ends_on") is not None and parsed is not None:
        first = _canonical_date(semester["starts_on"])
        last = _canonical_date(semester["ends_on"])
        if first is None or last is None or not first <= parsed <= last:
            reasons.append("outside_recorded_semester_boundaries")
    elif (semester.get("starts_on") is None) != (semester.get("ends_on") is None):
        reasons.append("invalid_semester_date_range")

    if row.get("semester_id") is not None:
        semester_exists = connection.execute(
            "SELECT 1 FROM semesters WHERE id=?", (row["semester_id"],)
        ).fetchone()
        if semester_exists is None:
            reasons.append("missing_historical_semester")

    link = assess_attendance_link_trust(connection, row)
    if link.ambiguous:
        reasons.append("active_quarantined_scheduled_occurrence")
    if link.inconsistent:
        reasons.append("structurally_inconsistent_scheduled_link")

    reason_codes = list(dict.fromkeys(reasons))
    return {
        "trust_state": "trusted" if not reason_codes else "excluded",
        "quality_reason_codes": reason_codes,
        "scheduled_occurrence_id": link.occurrence_id,
        "parsed_date": parsed.isoformat() if parsed else None,
    }


def _study_decision(
    row: dict[str, Any], *, as_of: date, reference_datetime: datetime
) -> dict[str, Any]:
    reasons: list[str] = []
    day = _canonical_date(row.get("session_date"))
    if day is None:
        reasons.append("invalid_calendar_date")
    elif day > as_of:
        reasons.append("future_study_date")

    reference = _study_reference_for_row(row, reference_datetime)
    valid = measured_study_row_valid(row, now=reference)
    if not valid and not reasons:
        reasons.append("invalid_or_unverifiable_study_record")
    if not reasons and day is not None:
        raw_start, raw_end = row.get("started_at"), row.get("ended_at")
        if raw_start and raw_end:
            try:
                start = datetime.fromisoformat(str(raw_start))
                end = datetime.fromisoformat(str(raw_end))
                if (start.tzinfo is None) != (end.tzinfo is None):
                    reasons.append("inconsistent_timestamp_timezone")
                elif start > reference or end > reference:
                    reasons.append("future_study_timestamp")
            except (TypeError, ValueError, OverflowError):
                reasons.append("invalid_study_timestamp")
    return {
        "trust_state": "trusted" if not reasons else "excluded",
        "quality_reason_codes": list(dict.fromkeys(reasons)),
        "parsed_date": day.isoformat() if day else None,
        "provenance": row.get("entry_method") or "unknown",
    }


def _within_range(raw_date: str | None, first: date | None, last: date | None) -> bool:
    if first is None or last is None:
        return True
    parsed = _canonical_date(raw_date)
    # Malformed rows remain visible as review items because their scope cannot
    # safely be inferred from a noncanonical stored date.
    return parsed is None or first <= parsed <= last


def load_analytics_snapshot(
    connection: sqlite3.Connection,
    semester_id: int,
    *,
    subject_id: int | None = None,
    kind: str | None = None,
    date_from: date | None = None,
    date_through: date | None = None,
    as_of: date | None = None,
    reference_datetime: datetime | None = None,
) -> dict[str, Any]:
    """Read all report inputs from one SQLite snapshot; never mutate the DB."""
    if not connection.in_transaction:
        connection.execute("BEGIN")
    reference_date = as_of or date.today()
    if not isinstance(reference_date, date) or isinstance(reference_date, datetime):
        raise ValueError("Analytics reference must be a calendar date.")
    reference_clock = reference_datetime or datetime.now().astimezone()
    if not isinstance(reference_clock, datetime):
        raise ValueError("Analytics clock must be a datetime.")

    semester_row = connection.execute(
        "SELECT id,name,starts_on,ends_on,is_current,created_at FROM semesters WHERE id=?",
        (semester_id,),
    ).fetchone()
    if semester_row is None:
        raise ValueError(f"Semester ID {semester_id} was not found.")
    semester = dict(semester_row)

    subject_clause = " AND s.id=?" if subject_id is not None else ""
    values: list[object] = [semester_id, semester_id, semester_id]
    if subject_id is not None:
        values.append(subject_id)
    rows = connection.execute(
        f"""SELECT a.*,s.name AS subject_name,s.code AS subject_code,
                    s.semester_id AS current_subject_semester,
                    sem.name AS snapshot_semester_name
             FROM attendance a JOIN subjects s ON s.id=a.subject_id
             LEFT JOIN semesters sem ON sem.id=a.semester_id
             WHERE (a.semester_id=? OR (a.semester_id IS NULL AND s.semester_id=?)
                    OR EXISTS (SELECT 1 FROM scheduled_sessions linked_scope
                               WHERE linked_scope.id=a.scheduled_session_id AND linked_scope.semester_id=?)){subject_clause}
             ORDER BY a.id""",
        values,
    ).fetchall()

    # Fetch schedules once so a corrupted attendance kind can still be scoped
    # through its explicitly linked occurrence, matching M02 forecast behavior.
    schedule_rows = connection.execute(
        "SELECT * FROM scheduled_sessions WHERE semester_id=? ORDER BY scheduled_on,id",
        (semester_id,),
    ).fetchall()
    schedule_by_id = {int(row["id"]): dict(row) for row in schedule_rows}

    attendance: list[dict[str, Any]] = []
    for sqlite_row in rows:
        row = dict(sqlite_row)
        linked_schedule = schedule_by_id.get(int(row["scheduled_session_id"])) if row.get("scheduled_session_id") is not None else None
        linked_kind = linked_schedule.get("kind") if linked_schedule else None
        if kind is not None and row.get("kind") != kind and linked_kind != kind:
            continue
        decision = _attendance_decision(connection, row, semester, as_of=reference_date)
        # The date filter applies to trustworthy historical facts. Excluded
        # records remain visible as scoped data-quality findings even when a
        # malformed/future/out-of-semester date falls outside the chart window.
        if decision["trust_state"] == "trusted" and not _within_range(row.get("occurred_on"), date_from, date_through):
            continue
        row.update(decision)
        attendance.append(row)

    subject_ids = {int(row["id"]) for row in connection.execute(
        "SELECT id FROM subjects WHERE semester_id=? ORDER BY name_key,id", (semester_id,)
    ).fetchall()}
    subject_ids.update(int(row["subject_id"]) for row in attendance)
    if subject_id is not None:
        subject_ids = {subject_id}
    subjects: list[dict[str, Any]] = []
    for sid in sorted(subject_ids):
        subject = connection.execute(
            "SELECT id,name,code,semester_id,created_at FROM subjects WHERE id=?", (sid,)
        ).fetchone()
        if subject is not None:
            subjects.append(dict(subject))

    # Include the full selected-semester timetable as context, plus any linked
    # occurrence referenced by a relevant attendance row even if malformed.
    linked_schedule_ids = {
        int(row["scheduled_session_id"]) for row in attendance if row.get("scheduled_session_id") is not None
    }
    schedule_ids = set(schedule_by_id) | linked_schedule_ids
    schedules: list[dict[str, Any]] = []
    for sid in sorted(schedule_ids):
        row = schedule_by_id.get(sid)
        if row is None:
            found = connection.execute("SELECT * FROM scheduled_sessions WHERE id=?", (sid,)).fetchone()
            row = dict(found) if found else None
        if row is None:
            continue
        # Linked occurrences are retained even when a corrupted link points
        # across subject/kind/date scope; that mismatch is itself review data.
        is_linked = sid in linked_schedule_ids
        if not is_linked and kind is not None and row.get("kind") != kind:
            continue
        if not is_linked and subject_id is not None and int(row["subject_id"]) != subject_id:
            continue
        if not is_linked and not _within_range(row.get("scheduled_on"), date_from, date_through):
            continue
        schedules.append(row)

    from pulsecli.timetable import get_generation_status

    def coverage_for(*, scoped_subject_id: int | None = None, scoped_kind: str | None = None) -> dict[str, Any]:
        complete, reason = get_generation_status(
            connection, semester_id, subject_id=scoped_subject_id, kind=scoped_kind
        )
        return {"complete": bool(complete), "reason": str(reason)}

    generation_coverage: dict[str, Any] = {
        "overall": coverage_for(scoped_subject_id=subject_id, scoped_kind=kind),
        "by_kind": {},
        "by_subject": {},
    }
    for scoped_kind in ("class", "lab"):
        if kind is None or kind == scoped_kind:
            generation_coverage["by_kind"][scoped_kind] = coverage_for(
                scoped_subject_id=subject_id, scoped_kind=scoped_kind
            )
    for subject in subjects:
        sid = int(subject["id"])
        if subject_id is not None and sid != subject_id:
            continue
        subject_coverage: dict[str, Any] = {"overall": coverage_for(scoped_subject_id=sid, scoped_kind=kind)}
        for scoped_kind in ("class", "lab"):
            if kind is None or kind == scoped_kind:
                subject_coverage[scoped_kind] = coverage_for(scoped_subject_id=sid, scoped_kind=scoped_kind)
        generation_coverage["by_subject"][str(sid)] = subject_coverage

    study: list[dict[str, Any]] = []
    unplaceable_study: list[dict[str, Any]] = []
    if date_from is not None and date_through is not None:
        study_rows = connection.execute("SELECT * FROM study_sessions ORDER BY id").fetchall()
        for sqlite_row in study_rows:
            row = dict(sqlite_row)
            raw = row.get("session_date")
            parsed = _canonical_date(raw)
            if parsed is None:
                decision = _study_decision(row, as_of=reference_date, reference_datetime=reference_clock)
                row.update(decision)
                study.append(row)
                unplaceable_study.append({"id": int(row["id"]), "reason_codes": ["invalid_calendar_date"], "raw_date": raw})
                continue
            if not (date_from <= parsed <= date_through):
                continue
            decision = _study_decision(row, as_of=reference_date, reference_datetime=reference_clock)
            row.update(decision)
            study.append(row)

    all_linked_ids = {
        int(row["scheduled_session_id"]) for row in connection.execute(
            "SELECT scheduled_session_id FROM attendance WHERE scheduled_session_id IS NOT NULL"
        ).fetchall()
    }
    past_without_outcome: list[int] = []
    pending_today: list[int] = []
    active_duplicate_occurrences: list[int] = []
    for row in schedules:
        if row["status"] != "scheduled":
            continue
        if int(row.get("identity_conflict") or 0):
            active_duplicate_occurrences.append(int(row["id"]))
        day = _canonical_date(row.get("scheduled_on"))
        if day is None:
            continue
        if int(row["id"]) in all_linked_ids:
            continue
        if day < reference_date:
            past_without_outcome.append(int(row["id"]))
        elif day == reference_date:
            pending_today.append(int(row["id"]))

    from pulsecli.settings import get_attendance_targets
    primary_target, secondary_target = get_attendance_targets(connection)

    return {
        "semester": semester,
        "attendance_targets": {"primary": int(primary_target), "secondary": int(secondary_target)},
        "subjects": subjects,
        "attendance": attendance,
        "study_sessions": study,
        "study_unplaceable": unplaceable_study,
        "scheduled_sessions": schedules,
        "schedule_quality": {
            "past_scheduled_without_outcome_ids": past_without_outcome,
            "pending_today_occurrence_ids": pending_today,
            "active_duplicate_occurrence_ids": active_duplicate_occurrences,
            "generation_coverage": generation_coverage,
        },
        "scope": {
            "semester_id": semester_id,
            "subject_id": subject_id,
            "kind": kind,
            "date_from": date_from.isoformat() if date_from else None,
            "date_through": date_through.isoformat() if date_through else None,
        },
        "as_of": reference_date.isoformat(),
        "generated_at": reference_clock.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
