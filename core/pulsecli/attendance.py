"""Attendance persistence, data-quality reporting, and exact safety calculations."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime

from pulsecli.normalization import normalize_name
from pulsecli.attendance_trust import assess_attendance_link_trust
from pulsecli.attendance_dates import (
    parse_canonical_attendance_date, validate_completed_attendance_date,
)
from pulsecli.timetable_validation import (
    validate_attendance_semester_date, attendance_date_within_semester,
    is_unambiguous_active_occurrence,
)

VALID_KINDS = {'class', 'lab'}
VALID_STATUSES = {'attended', 'skipped'}
MIN_TARGET = 1
MAX_TARGET = 99


@dataclass(frozen=True)
class AttendanceSummary:
    total: int
    attended: int
    skipped: int
    invalid_records: int = 0
    unresolved_records: int = 0
    out_of_semester_records: int = 0
    ambiguous_linked_records: int = 0
    inconsistent_linked_records: int = 0

    @property
    def percentage(self) -> float | None:
        return self.attended / self.total * 100 if self.total else None


@dataclass(frozen=True)
class AttendanceSafety:
    target: int
    skips_available: int | None = None
    consecutive_attends_needed: int | None = None
    no_data: bool = False

    @property
    def is_safe(self) -> bool:
        return self.skips_available is not None


def _validate_completed_date(value: date | None, label: str = 'Attendance date') -> date:
    return validate_completed_attendance_date(value, label)


def _parse_record_date(value: object) -> date | None:
    return parse_canonical_attendance_date(value)


def add_subject(connection: sqlite3.Connection, name: str, code: str | None = None, semester_name: str | None = None) -> int:
    """Backward-compatible entry point for subject creation."""
    from pulsecli.academics import create_subject
    return create_subject(connection, name, code=code, semester_name=semester_name)


def list_subjects(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return connection.execute(
        """SELECT s.id,s.name,s.name_key,s.code,s.semester_id,sem.name AS semester,s.created_at
           FROM subjects s LEFT JOIN semesters sem ON sem.id=s.semester_id
           ORDER BY s.name_key,s.id"""
    ).fetchall()


def find_subject(connection: sqlite3.Connection, name: str) -> sqlite3.Row:
    key = normalize_name(name)
    if not key:
        raise ValueError('Subject name cannot be empty.')
    rows = connection.execute(
        'SELECT id,name,semester_id FROM subjects WHERE name_key=? ORDER BY id', (key,)
    ).fetchall()
    if not rows:
        raise ValueError(f'Subject {name!r} was not found. Add it first with: pulse subject add "{name}"')
    if len(rows) > 1:
        choices = ', '.join(f"{row['name']} (ID {row['id']})" for row in rows)
        raise ValueError(f'Subject name {name!r} is ambiguous after Unicode normalization: {choices}. Rename one subject to resolve the collision.')
    return rows[0]


def log_attendance(
    connection: sqlite3.Connection,
    subject_name: str,
    status: str,
    kind: str = 'class',
    occurred_on: date | None = None,
    note: str = '',
    session_number: int = 1,
    scheduled_session_id: int | None = None,
) -> int:
    normalized_status = status.strip().casefold() if isinstance(status, str) else ''
    normalized_kind = kind.strip().casefold() if isinstance(kind, str) else ''
    if normalized_status not in VALID_STATUSES:
        raise ValueError("Status must be 'attended' or 'skipped'.")
    if normalized_kind not in VALID_KINDS:
        raise ValueError("Kind must be 'class' or 'lab'.")
    if not isinstance(session_number, int) or isinstance(session_number, bool) or session_number < 1:
        raise ValueError('Session number must be a positive whole integer.')
    subject = find_subject(connection, subject_name)
    scheduled_id: int | None = None
    if scheduled_session_id is not None:
        if not isinstance(scheduled_session_id, int) or isinstance(scheduled_session_id, bool) or scheduled_session_id < 1:
            raise ValueError('Scheduled-session ID must be a positive whole integer.')
        scheduled = connection.execute("SELECT * FROM scheduled_sessions WHERE id=?", (scheduled_session_id,)).fetchone()
        if scheduled is None:
            raise ValueError(f'Scheduled session #{scheduled_session_id} was not found.')
        if scheduled['status'] != 'scheduled':
            raise ValueError(f'Scheduled session #{scheduled_session_id} is cancelled and cannot receive attendance.')
        if not is_unambiguous_active_occurrence(scheduled):
            raise ValueError(
                f'Scheduled session #{scheduled_session_id} has an ambiguous duplicate physical identity; '
                'reconcile the existing occurrences before recording attendance.'
            )
        if int(scheduled['subject_id']) != int(subject['id']) or str(scheduled['kind']) != normalized_kind:
            raise ValueError('Selected scheduled session does not match the subject and class/lab kind.')
        if subject['semester_id'] is None or int(subject['semester_id']) != int(scheduled['semester_id']):
            raise ValueError('Selected scheduled session does not match the subject semester assignment.')
        if occurred_on is None:
            completed_date = _validate_completed_date(date.fromisoformat(str(scheduled['scheduled_on'])))
        else:
            completed_date = _validate_completed_date(occurred_on)
        completed_date = validate_attendance_semester_date(
            connection, int(scheduled['semester_id']), completed_date
        )
        if completed_date.isoformat() != str(scheduled['scheduled_on']):
            raise ValueError('Attendance date must exactly match the selected scheduled occurrence date.')
        if connection.execute('SELECT 1 FROM attendance WHERE scheduled_session_id=?', (scheduled_session_id,)).fetchone():
            raise ValueError(f'Scheduled session #{scheduled_session_id} already has a linked attendance record.')
        if subject['semester_id'] != scheduled['semester_id']:
            raise ValueError('Attendance semester snapshot must match the scheduled occurrence semester.')
        scheduled_id = scheduled_session_id
    else:
        completed_date = _validate_completed_date(occurred_on)
        if subject['semester_id'] is not None:
            completed_date = validate_attendance_semester_date(
                connection, int(subject['semester_id']), completed_date
            )
    if not isinstance(note, str):
        raise ValueError('Attendance note must be text.')
    try:
        cursor = connection.execute(
            """INSERT INTO attendance
               (subject_id,semester_id,kind,status,occurred_on,note,session_number,scheduled_session_id)
               VALUES (?,?,?,?,?,?,?,?)""",
            (subject['id'], subject['semester_id'], normalized_kind, normalized_status,
             completed_date.isoformat(), note.strip(), session_number, scheduled_id),
        )
    except sqlite3.IntegrityError as exc:
        if 'idx_attendance_scheduled_session_unique' in str(exc) or 'attendance.scheduled_session_id' in str(exc):
            raise ValueError('The selected scheduled occurrence already has a linked attendance record.') from exc
        if 'idx_attendance_session_unique' in str(exc) or 'UNIQUE constraint failed: attendance.subject_id' in str(exc):
            raise ValueError(
                f"Attendance session {session_number} for {subject['name']} on {completed_date.isoformat()} ({normalized_kind}) already exists. Use --session with a different number."
            ) from exc
        raise
    return int(cursor.lastrowid)


def summarize_attendance(connection: sqlite3.Connection, subject_id: int | None = None, kind: str | None = None) -> AttendanceSummary:
    clauses: list[str] = []
    values: list[object] = []
    if subject_id is not None:
        clauses.append('a.subject_id=?')
        values.append(subject_id)
    if kind is not None:
        normalized_kind = kind.strip().casefold() if isinstance(kind, str) else ''
        if normalized_kind not in VALID_KINDS:
            raise ValueError("Kind must be 'class' or 'lab'.")
        clauses.append('a.kind=?')
        values.append(normalized_kind)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ''
    rows = connection.execute(
        f"""SELECT a.id,a.subject_id,a.kind,a.status,a.occurred_on,a.session_number,
                  a.semester_id,a.scheduled_session_id,sem.starts_on,sem.ends_on
           FROM attendance a LEFT JOIN semesters sem ON sem.id=a.semester_id {where}
           ORDER BY a.id""", values,
    ).fetchall()
    valid_dates = [row for row in rows if _parse_record_date(row['occurred_on']) is not None]
    unresolved = [row for row in valid_dates if row['session_number'] is None]
    out_of_semester = []
    ambiguous_links = []
    inconsistent_links = []
    trusted = []
    for row in valid_dates:
        in_bounds = True
        if row['semester_id'] is not None and row['starts_on'] is not None and row['ends_on'] is not None:
            try:
                in_bounds = attendance_date_within_semester(connection, int(row['semester_id']), row['occurred_on'])
            except ValueError:
                in_bounds = False
        if not in_bounds:
            out_of_semester.append(row)
        link_trust = assess_attendance_link_trust(connection, row)
        if link_trust.ambiguous:
            ambiguous_links.append(row)
        if link_trust.inconsistent:
            inconsistent_links.append(row)
        if in_bounds and row['session_number'] is not None and link_trust.trusted:
            trusted.append(row)
    attended = sum(1 for row in trusted if row['status'] == 'attended')
    skipped = sum(1 for row in trusted if row['status'] == 'skipped')
    return AttendanceSummary(
        len(trusted), attended, skipped,
        len(rows) - len(valid_dates), len(unresolved), len(out_of_semester),
        len(ambiguous_links), len(inconsistent_links),
    )


def attendance_requires_review(
    *,
    summary: AttendanceSummary | None = None,
    quality: dict[str, object] | None = None,
) -> bool:
    """Authoritative predicate for attendance data-quality suppression.

    A category summary is reviewed when any of its rows is invalid or has an
    unresolved session identity. Aggregate quality additionally includes the
    stable global invalid/future/unresolved ID collections.
    """
    if summary is not None and (
        getattr(summary, "invalid_records", 0) or getattr(summary, "unresolved_records", 0)
        or getattr(summary, "out_of_semester_records", 0)
        or getattr(summary, "ambiguous_linked_records", 0)
        or getattr(summary, "inconsistent_linked_records", 0)
    ):
        return True
    if quality is not None:
        return any(bool(quality.get(key)) for key in (
            'unresolved_legacy_ids', 'malformed_ids', 'future_ids', 'out_of_semester_ids',
            'ambiguous_linked_attendance_ids', 'inconsistent_linked_attendance_ids',
        ))
    return False


def calculate_safety(attended: int, total: int, target: int) -> AttendanceSafety:
    """Use integer arithmetic for exact minimum-target attendance planning."""
    if not isinstance(target, int) or isinstance(target, bool) or not MIN_TARGET <= target <= MAX_TARGET:
        raise ValueError('Target must be a whole percentage between 1 and 99.')
    if (not isinstance(total, int) or isinstance(total, bool) or
        not isinstance(attended, int) or isinstance(attended, bool) or
        total < 0 or attended < 0 or attended > total):
        raise ValueError('Attendance counts must be whole integers satisfying 0 <= attended <= total.')
    if total == 0:
        return AttendanceSafety(target=target, no_data=True)
    if attended * 100 >= target * total:
        skips = (attended * 100 - target * total) // target
        return AttendanceSafety(target=target, skips_available=skips)
    numerator = target * total - attended * 100
    denominator = 100 - target
    needed = (numerator + denominator - 1) // denominator
    return AttendanceSafety(target=target, consecutive_attends_needed=needed)


def attendance_data_quality_for_subject(connection: sqlite3.Connection, subject_id: int) -> dict[str, list[int]]:
    rows = connection.execute(
        """SELECT a.id,a.subject_id,a.occurred_on,a.kind,a.session_number,a.semester_id,
                  a.scheduled_session_id,sem.starts_on,sem.ends_on
           FROM attendance a LEFT JOIN semesters sem ON sem.id=a.semester_id
           WHERE a.subject_id=? ORDER BY a.id""",
        (subject_id,),
    ).fetchall()
    result = {
        'unresolved': [], 'malformed': [], 'future': [], 'out_of_semester': [],
        'class_unresolved': [], 'lab_unresolved': [],
        'ambiguous_linked_attendance': [], 'ambiguous_linked_occurrences': [],
        'inconsistent_linked_attendance': [], 'inconsistent_linked_occurrences': [],
        'class_ambiguous_linked': [], 'lab_ambiguous_linked': [],
        'class_inconsistent_linked': [], 'lab_inconsistent_linked': [],
    }
    for row in rows:
        rid = int(row['id'])
        raw = row['occurred_on']
        parsed = parse_canonical_attendance_date(raw, allow_future=True)
        if parsed is None:
            result['malformed'].append(rid)
        elif parsed > date.today():
            result['future'].append(rid)
        elif row['semester_id'] is not None and row['starts_on'] is not None and row['ends_on'] is not None:
            try:
                if not attendance_date_within_semester(connection, int(row['semester_id']), raw):
                    result['out_of_semester'].append(rid)
            except ValueError:
                result['out_of_semester'].append(rid)
        if row['session_number'] is None:
            result['unresolved'].append(rid)
            result[f"{row['kind']}_unresolved"].append(rid)
        link_trust = assess_attendance_link_trust(connection, row)
        if link_trust.ambiguous:
            result['ambiguous_linked_attendance'].append(rid)
            if link_trust.occurrence_id is not None:
                result['ambiguous_linked_occurrences'].append(link_trust.occurrence_id)
            result[f"{row['kind']}_ambiguous_linked"].append(rid)
        if link_trust.inconsistent:
            result['inconsistent_linked_attendance'].append(rid)
            if link_trust.occurrence_id is not None:
                result['inconsistent_linked_occurrences'].append(link_trust.occurrence_id)
            result[f"{row['kind']}_inconsistent_linked"].append(rid)
    return result


def attendance_rows(connection: sqlite3.Connection) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    for subject in list_subjects(connection):
        sid = int(subject['id'])
        results.append({
            'id': sid,
            'name': str(subject['name']),
            'code': str(subject['code']) if subject['code'] else None,
            'semester': str(subject['semester']) if subject['semester'] else None,
            'overall': summarize_attendance(connection, sid),
            'class': summarize_attendance(connection, sid, 'class'),
            'lab': summarize_attendance(connection, sid, 'lab'),
            'quality': attendance_data_quality_for_subject(connection, sid),
        })
    return results


def attendance_data_quality(connection: sqlite3.Connection) -> dict[str, object]:
    """Return stable IDs for unresolved, invalid, and untrusted linked records."""
    rows = connection.execute(
        """SELECT a.id,a.subject_id,a.occurred_on,a.kind,a.session_number,a.semester_id,
                  a.scheduled_session_id,sem.starts_on,sem.ends_on
           FROM attendance a LEFT JOIN semesters sem ON sem.id=a.semester_id ORDER BY a.id"""
    ).fetchall()
    malformed: list[int] = []
    future: list[int] = []
    out_of_semester: list[int] = []
    unresolved: list[int] = []
    ambiguous_attendance: list[int] = []
    ambiguous_occurrences: list[int] = []
    inconsistent_attendance: list[int] = []
    inconsistent_occurrences: list[int] = []
    by_subject: dict[int, dict[str, list[int]]] = {}
    groups: dict[tuple[int, str, str], dict[str, list[int]]] = {}
    for row in rows:
        rid, sid = int(row['id']), int(row['subject_id'])
        raw, kind = row['occurred_on'], str(row['kind'])
        parsed_any_date = parse_canonical_attendance_date(raw, allow_future=True)
        parsed = _parse_record_date(raw)
        if parsed_any_date is None:
            malformed.append(rid)
        elif parsed is None and parsed_any_date > date.today():
            future.append(rid)
        elif parsed is not None and row['semester_id'] is not None and row['starts_on'] is not None and row['ends_on'] is not None:
            try:
                if not attendance_date_within_semester(connection, int(row['semester_id']), raw):
                    out_of_semester.append(rid)
            except ValueError:
                out_of_semester.append(rid)
        if row['session_number'] is None:
            unresolved.append(rid)
            by_subject.setdefault(sid, {}).setdefault('all', []).append(rid)
            by_subject.setdefault(sid, {}).setdefault(kind, []).append(rid)
            groups.setdefault((sid, str(raw), kind), {'unresolved': [], 'resolved': []})['unresolved'].append(rid)
        elif parsed is not None:
            groups.setdefault((sid, str(raw), kind), {'unresolved': [], 'resolved': []})['resolved'].append(rid)

        link_trust = assess_attendance_link_trust(connection, row)
        subject_quality = by_subject.setdefault(sid, {})
        if link_trust.ambiguous:
            ambiguous_attendance.append(rid)
            subject_quality.setdefault(f'{kind}_ambiguous_linked', []).append(rid)
            if link_trust.occurrence_id is not None:
                ambiguous_occurrences.append(link_trust.occurrence_id)
        if link_trust.inconsistent:
            inconsistent_attendance.append(rid)
            subject_quality.setdefault(f'{kind}_inconsistent_linked', []).append(rid)
            if link_trust.occurrence_id is not None:
                inconsistent_occurrences.append(link_trust.occurrence_id)

    collisions = [
        {'subject_id': sid, 'date': raw, 'kind': kind,
         'unresolved_ids': group['unresolved'], 'resolved_ids': group['resolved']}
        for (sid, raw, kind), group in groups.items()
        if group['unresolved'] and group['resolved']
    ]
    unresolved_groups = [
        {'subject_id': sid, 'date': raw, 'kind': kind, 'record_ids': group['unresolved']}
        for (sid, raw, kind), group in groups.items() if len(group['unresolved']) > 1
    ]
    return {
        'malformed_ids': malformed, 'future_ids': future,
        'out_of_semester_ids': out_of_semester,
        'unresolved_legacy_ids': unresolved,
        'ambiguous_linked_attendance_ids': ambiguous_attendance,
        'ambiguous_linked_occurrence_ids': sorted(set(ambiguous_occurrences)),
        'inconsistent_linked_attendance_ids': inconsistent_attendance,
        'inconsistent_linked_occurrence_ids': sorted(set(inconsistent_occurrences)),
        'ambiguous_legacy_groups': len(unresolved_groups),
        'unresolved_groups': unresolved_groups,
        'resolved_collision_groups': collisions,
        'by_subject': by_subject,
    }


def attendance_history(connection: sqlite3.Connection, subject_name: str | None = None, limit: int = 20) -> list[sqlite3.Row]:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError('Limit must be a positive whole integer.')
    base = """SELECT a.id AS record_id,a.occurred_on,s.name AS subject,s.code,
                     sem.name AS semester,a.kind,a.status,a.note,a.created_at,a.session_number
              FROM attendance a JOIN subjects s ON s.id=a.subject_id
              LEFT JOIN semesters sem ON sem.id=a.semester_id"""
    if subject_name:
        subject = find_subject(connection, subject_name)
        return connection.execute(base + ' WHERE a.subject_id=? ORDER BY a.occurred_on DESC,a.id DESC LIMIT ?', (subject['id'], limit)).fetchall()
    return connection.execute(base + ' ORDER BY a.occurred_on DESC,a.id DESC LIMIT ?', (limit,)).fetchall()


def _require_record(connection: sqlite3.Connection, record_id: int) -> sqlite3.Row:
    if not isinstance(record_id, int) or isinstance(record_id, bool) or record_id < 1:
        raise ValueError('Attendance record ID must be a positive integer.')
    row = connection.execute('SELECT id,subject_id,semester_id,kind,status,occurred_on,note,session_number,scheduled_session_id FROM attendance WHERE id=?', (record_id,)).fetchone()
    if row is None:
        raise ValueError(f'Attendance record ID {record_id} was not found.')
    return row


def edit_attendance(connection: sqlite3.Connection, record_id: int, *, status: str | None = None,
                    kind: str | None = None, occurred_on: date | None = None,
                    note: str | None = None, session_number: int | None = None,
                    unlink_scheduled_session: bool = False) -> int:
    row = _require_record(connection, record_id)
    linked = row['scheduled_session_id']
    link_trust = assess_attendance_link_trust(connection, row) if linked is not None else None
    if unlink_scheduled_session and linked is None:
        raise ValueError(f'Attendance record #{record_id} is not linked to a scheduled occurrence.')
    updates: list[str] = []
    values: list[object] = []
    if status is not None:
        normalized = status.strip().casefold() if isinstance(status, str) else ''
        if normalized not in VALID_STATUSES:
            raise ValueError("Status must be 'attended' or 'skipped'.")
        updates.append('status=?'); values.append(normalized)
    if kind is not None:
        normalized_kind = kind.strip().casefold() if isinstance(kind, str) else ''
        if normalized_kind not in VALID_KINDS:
            raise ValueError("Kind must be 'class' or 'lab'.")
        updates.append('kind=?'); values.append(normalized_kind)
    if occurred_on is not None:
        corrected = _validate_completed_date(occurred_on)
        corrected = validate_attendance_semester_date(
            connection, int(row['semester_id']) if row['semester_id'] is not None else None,
            corrected,
        )
        updates.append('occurred_on=?'); values.append(corrected.isoformat())
    if note is not None:
        if not isinstance(note, str):
            raise ValueError('Attendance note must be text.')
        updates.append('note=?'); values.append(note.strip())
    if session_number is not None:
        if not isinstance(session_number, int) or isinstance(session_number, bool) or session_number < 1:
            raise ValueError('Session number must be a positive whole integer.')
        updates.append('session_number=?'); values.append(session_number)
    if not updates and not unlink_scheduled_session:
        raise ValueError('No changes supplied. Use --status, --kind, --date, --note, --session, or --unlink-scheduled-session.')
    if linked is not None and not unlink_scheduled_session:
        scheduled = connection.execute("SELECT kind,scheduled_on FROM scheduled_sessions WHERE id=?", (linked,)).fetchone()
        if ((kind is not None and kind.strip().casefold() != str(scheduled['kind']))
                or (occurred_on is not None and occurred_on.isoformat() != str(scheduled['scheduled_on']))):
            raise ValueError('This edit would make the linked attendance inconsistent. Use --unlink-scheduled-session to explicitly unlink before correcting it.')
    if unlink_scheduled_session:
        if link_trust is not None and not link_trust.trusted:
            if session_number is not None:
                raise ValueError(
                    'This linked occurrence is not trustworthy. Unlink it first; its session identity '
                    'will return to unresolved, then use attendance reconcile with a verified session number.'
                )
            updates.append('scheduled_session_id=NULL')
            updates.append('session_number=NULL')
        else:
            updates.append('scheduled_session_id=NULL')
    values.append(record_id)
    try:
        connection.execute(f"UPDATE attendance SET {', '.join(updates)} WHERE id=?", values)
    except sqlite3.IntegrityError as exc:
        if 'UNIQUE constraint failed: attendance.subject_id' in str(exc):
            raise ValueError('The correction conflicts with another attendance record using the same session identity.') from exc
        raise
    return int(row['id'])


def reconcile_attendance_session(connection: sqlite3.Connection, record_id: int, session_number: int) -> int:
    row = _require_record(connection, record_id)
    if row['scheduled_session_id'] is not None:
        raise ValueError(f'Attendance record #{record_id} is still linked; unlink the scheduled occurrence before reconciling its session identity.')
    if row['session_number'] is not None:
        raise ValueError(f'Attendance record #{record_id} already has a resolved session number.')
    if not isinstance(session_number, int) or isinstance(session_number, bool) or session_number < 1:
        raise ValueError('Session number must be a positive whole integer.')
    try:
        connection.execute('UPDATE attendance SET session_number=? WHERE id=?', (session_number, record_id))
    except sqlite3.IntegrityError as exc:
        raise ValueError('That session identity is already assigned to another record. Review the legacy history before reconciling.') from exc
    return int(record_id)



def link_attendance_to_scheduled_session(connection: sqlite3.Connection, record_id: int, scheduled_session_id: int) -> int:
    """Explicitly link one existing completed record; never create a second row."""
    row = _require_record(connection, record_id)
    if row['session_number'] is None:
        raise ValueError(f'Attendance record #{record_id} has unresolved session identity; reconcile it before linking.')
    if _parse_record_date(row['occurred_on']) is None:
        raise ValueError(f'Attendance record #{record_id} does not have a canonical, non-future completed calendar date.')
    if not isinstance(scheduled_session_id, int) or isinstance(scheduled_session_id, bool) or scheduled_session_id < 1:
        raise ValueError('Scheduled-session ID must be a positive whole integer.')
    existing_link = connection.execute('SELECT scheduled_session_id FROM attendance WHERE id=?', (record_id,)).fetchone()[0]
    if existing_link is not None:
        raise ValueError(f'Attendance record #{record_id} is already linked. Unlink it explicitly before relinking.')
    scheduled = connection.execute('SELECT * FROM scheduled_sessions WHERE id=?', (scheduled_session_id,)).fetchone()
    if scheduled is None:
        raise ValueError(f'Scheduled session #{scheduled_session_id} was not found.')
    if scheduled['status'] != 'scheduled':
        raise ValueError(f'Scheduled session #{scheduled_session_id} is cancelled and cannot be linked.')
    if not is_unambiguous_active_occurrence(scheduled):
        raise ValueError(
            f'Scheduled session #{scheduled_session_id} has an ambiguous duplicate physical identity; '
            'reconcile the existing occurrences before linking attendance.'
        )
    if (int(row['subject_id']) != int(scheduled['subject_id'])
            or str(row['kind']) != str(scheduled['kind'])
            or str(row['occurred_on']) != str(scheduled['scheduled_on'])):
        raise ValueError('Existing attendance does not match the scheduled occurrence subject, kind and date.')
    detail = connection.execute('SELECT semester_id FROM attendance WHERE id=?', (record_id,)).fetchone()
    subject = connection.execute('SELECT semester_id FROM subjects WHERE id=?', (row['subject_id'],)).fetchone()
    if (detail['semester_id'] is None or int(detail['semester_id']) != int(scheduled['semester_id'])
            or subject is None or subject['semester_id'] is None
            or int(subject['semester_id']) != int(scheduled['semester_id'])):
        raise ValueError('Existing attendance semester snapshot must match the scheduled occurrence semester.')
    if connection.execute('SELECT 1 FROM attendance WHERE scheduled_session_id=?', (scheduled_session_id,)).fetchone():
        raise ValueError(f'Scheduled session #{scheduled_session_id} already has an attendance record linked.')
    try:
        connection.execute('UPDATE attendance SET scheduled_session_id=? WHERE id=?', (scheduled_session_id, record_id))
    except sqlite3.IntegrityError as exc:
        raise ValueError(f'Could not link attendance record #{record_id}: {exc}') from exc
    return int(record_id)


def reconcile_attendance_semester(connection: sqlite3.Connection, record_id: int, semester_id: int) -> int:
    """Explicitly assign or correct a historical semester snapshot after review."""
    row = connection.execute(
        "SELECT id,semester_id,occurred_on,scheduled_session_id FROM attendance WHERE id=?", (record_id,)
    ).fetchone()
    if row is None:
        raise ValueError(f'Attendance record ID {record_id} was not found.')
    if row['semester_id'] is not None and int(row['semester_id']) == semester_id:
        raise ValueError(f'Attendance record #{record_id} already has the selected semester snapshot.')
    if row['scheduled_session_id'] is not None:
        raise ValueError('Unlink the scheduled occurrence explicitly before correcting a semester snapshot.')
    if not isinstance(semester_id, int) or isinstance(semester_id, bool) or semester_id < 1:
        raise ValueError('Semester ID must be a positive whole integer.')
    from pulsecli.timetable_validation import parse_iso_date, semester_date_range
    first, last = semester_date_range(connection, semester_id)
    parsed = parse_iso_date(row['occurred_on'], 'Attendance date')
    if not first <= parsed <= last:
        raise ValueError(f'Attendance record #{record_id} date {parsed.isoformat()} falls outside the selected semester boundaries.')
    if parsed > date.today():
        raise ValueError('Future-dated attendance cannot be assigned to a semester.')
    connection.execute('UPDATE attendance SET semester_id=? WHERE id=?', (semester_id, record_id))
    return int(record_id)

def delete_attendance(connection: sqlite3.Connection, record_id: int) -> int:
    _require_record(connection, record_id)
    connection.execute('DELETE FROM attendance WHERE id=?', (record_id,))
    return int(record_id)
