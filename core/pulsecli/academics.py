"""Semester and subject-code/name management for academic records."""
from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime

from pulsecli.normalization import normalize_name

_CODE_PATTERN = re.compile(r'^[A-Z0-9][A-Z0-9._-]{0,19}$')


def _clean_code(code: str | None) -> str | None:
    if code is None:
        return None
    clean = code.strip().upper()
    if not clean:
        return None
    if not _CODE_PATTERN.fullmatch(clean):
        raise ValueError('Subject code must be 1–20 characters: letters, digits, dot, underscore, or hyphen.')
    return clean


def _clean_date(value: date | None, label: str) -> date | None:
    if value is not None and (not isinstance(value, date) or isinstance(value, datetime)):
        raise ValueError(f'{label} must be a valid calendar date.')
    return value


def add_semester(connection: sqlite3.Connection, name: str, starts_on: date | None = None,
                 ends_on: date | None = None, make_current: bool = False) -> int:
    clean_name = name.strip() if isinstance(name, str) else ''
    if not clean_name:
        raise ValueError('Semester name cannot be empty.')
    starts_on = _clean_date(starts_on, 'Semester start')
    ends_on = _clean_date(ends_on, 'Semester end')
    if (starts_on is None) != (ends_on is None):
        raise ValueError('Provide both semester start and end dates, or neither.')
    if starts_on and ends_on and starts_on > ends_on:
        raise ValueError('Semester start date cannot be after its end date.')
    # A savepoint preserves caller-owned transaction work if insertion fails.
    connection.execute('SAVEPOINT add_semester_atomic')
    try:
        if make_current:
            connection.execute('UPDATE semesters SET is_current=0 WHERE is_current=1')
        cursor = connection.execute(
            'INSERT INTO semesters(name,starts_on,ends_on,is_current) VALUES (?,?,?,?)',
            (clean_name, starts_on.isoformat() if starts_on else None,
             ends_on.isoformat() if ends_on else None, int(make_current)),
        )
        result = int(cursor.lastrowid)
        connection.execute('RELEASE SAVEPOINT add_semester_atomic')
        return result
    except sqlite3.IntegrityError as exc:
        connection.execute('ROLLBACK TO SAVEPOINT add_semester_atomic')
        connection.execute('RELEASE SAVEPOINT add_semester_atomic')
        raise ValueError(f'Semester {clean_name!r} already exists or violates a semester constraint.') from exc
    except Exception:
        connection.execute('ROLLBACK TO SAVEPOINT add_semester_atomic')
        connection.execute('RELEASE SAVEPOINT add_semester_atomic')
        raise


def list_semesters(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return connection.execute(
        'SELECT id,name,starts_on,ends_on,is_current,created_at FROM semesters ORDER BY starts_on IS NULL,starts_on,name COLLATE NOCASE'
    ).fetchall()


def find_semester(connection: sqlite3.Connection, name: str) -> sqlite3.Row:
    clean = name.strip() if isinstance(name, str) else ''
    rows = connection.execute('SELECT id,name FROM semesters WHERE name=? COLLATE NOCASE', (clean,)).fetchall()
    if not rows:
        raise ValueError(f'Semester {name!r} was not found. Add it first with: pulse semester add "{name}".')
    if len(rows) > 1:
        raise ValueError(f'Semester name {name!r} is ambiguous.')
    return rows[0]


def set_current_semester(connection: sqlite3.Connection, name: str) -> None:
    row = find_semester(connection, name)
    connection.execute('SAVEPOINT set_current_semester_atomic')
    try:
        connection.execute('UPDATE semesters SET is_current=0 WHERE is_current=1')
        connection.execute('UPDATE semesters SET is_current=1 WHERE id=?', (row['id'],))
        connection.execute('RELEASE SAVEPOINT set_current_semester_atomic')
    except Exception:
        connection.execute('ROLLBACK TO SAVEPOINT set_current_semester_atomic')
        connection.execute('RELEASE SAVEPOINT set_current_semester_atomic')
        raise


def create_subject(connection: sqlite3.Connection, name: str, code: str | None = None,
                   semester_name: str | None = None) -> int:
    clean_name = name.strip() if isinstance(name, str) else ''
    key = normalize_name(clean_name)
    if not key:
        raise ValueError('Subject name cannot be empty.')
    clean_code = _clean_code(code)
    semester_id = int(find_semester(connection, semester_name)['id']) if semester_name else None
    collisions = connection.execute('SELECT id,name FROM subjects WHERE name_key=?', (key,)).fetchall()
    if collisions:
        existing = ', '.join(f"{r['name']} (ID {r['id']})" for r in collisions)
        raise ValueError(f'Subject name conflicts under Unicode normalization with: {existing}. Use a distinct name.')
    try:
        cursor = connection.execute(
            'INSERT INTO subjects(name,name_key,code,semester_id) VALUES (?,?,?,?)',
            (clean_name, key, clean_code, semester_id),
        )
    except sqlite3.IntegrityError as exc:
        message = str(exc).lower()
        if 'subjects.name' in message:
            raise ValueError(f'Subject {clean_name!r} already exists.') from exc
        if 'subjects.code' in message or 'idx_subjects_code_unique' in message:
            raise ValueError(f'Subject code {clean_code!r} is already assigned.') from exc
        raise ValueError(f'Could not add subject {clean_name!r}: {exc}') from exc
    return int(cursor.lastrowid)


def _find_subject_row(connection: sqlite3.Connection, name: str) -> sqlite3.Row:
    key = normalize_name(name)
    rows = connection.execute('SELECT id,name FROM subjects WHERE name_key=? ORDER BY id', (key,)).fetchall()
    if not rows:
        raise ValueError(f'Subject {name!r} was not found.')
    if len(rows) > 1:
        choices = ', '.join(f"{r['name']} (ID {r['id']})" for r in rows)
        raise ValueError(f'Subject name {name!r} is ambiguous after Unicode normalization: {choices}. Rename one subject to resolve the collision.')
    return rows[0]


def rename_subject(connection: sqlite3.Connection, old_name: str | int, new_name: str) -> int:
    # Stable IDs allow a user to resolve a legacy Unicode collision without
    # having to match an ambiguous display name.
    if isinstance(old_name, int) and not isinstance(old_name, bool):
        subject = connection.execute('SELECT id,name FROM subjects WHERE id=?', (old_name,)).fetchone()
        if subject is None:
            raise ValueError(f'Subject ID {old_name} was not found.')
    else:
        subject = _find_subject_row(connection, str(old_name))
    clean_new = new_name.strip() if isinstance(new_name, str) else ''
    new_key = normalize_name(clean_new)
    if not new_key:
        raise ValueError('New subject name cannot be empty.')
    collisions = connection.execute('SELECT id,name FROM subjects WHERE name_key=? AND id<>?', (new_key, subject['id'])).fetchall()
    if collisions:
        choices = ', '.join(f"{r['name']} (ID {r['id']})" for r in collisions)
        raise ValueError(f'New subject name conflicts under Unicode normalization with: {choices}.')
    try:
        connection.execute('UPDATE subjects SET name=?,name_key=? WHERE id=?', (clean_new, new_key, subject['id']))
    except sqlite3.IntegrityError as exc:
        raise ValueError(f'Subject name {clean_new!r} is already in use.') from exc
    return int(subject['id'])


def subject_name_collisions(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return connection.execute(
        '''SELECT name_key,COUNT(*) AS count,GROUP_CONCAT(name,' | ') AS names,
                  GROUP_CONCAT(id,',') AS ids
           FROM subjects GROUP BY name_key HAVING COUNT(*)>1 ORDER BY name_key'''
    ).fetchall()


def update_subject(connection: sqlite3.Connection, name: str, *, code: str | None = None,
                   semester_name: str | None = None, unassign_semester: bool = False) -> None:
    if code is None and semester_name is None and not unassign_semester:
        raise ValueError('Specify --code, --semester, or --unassign-semester.')
    subject = _find_subject_row(connection, name)
    if semester_name is not None and unassign_semester:
        raise ValueError('Use either --semester or --unassign-semester, not both.')
    current = connection.execute('SELECT semester_id FROM subjects WHERE id=?', (subject['id'],)).fetchone()
    proposed_semester = int(find_semester(connection, semester_name)['id']) if semester_name is not None else (None if unassign_semester else current['semester_id'])
    if proposed_semester != current['semester_id']:
        scheduled = connection.execute(
            'SELECT 1 FROM timetable_rules WHERE subject_id=? UNION ALL SELECT 1 FROM scheduled_sessions WHERE subject_id=? LIMIT 1',
            (subject['id'], subject['id']),
        ).fetchone()
        if scheduled:
            raise ValueError('This subject has timetable rules or scheduled history. Its semester assignment is frozen to protect timetable and attendance snapshots.')
    updates: list[str] = []
    values: list[object] = []
    if code is not None:
        updates.append('code=?'); values.append(_clean_code(code))
    if semester_name is not None:
        updates.append('semester_id=?'); values.append(proposed_semester)
    elif unassign_semester:
        updates.append('semester_id=NULL')
    values.append(int(subject['id']))
    try:
        connection.execute(f"UPDATE subjects SET {', '.join(updates)} WHERE id=?", values)
    except sqlite3.IntegrityError as exc:
        if 'subjects.code' in str(exc).lower() or 'idx_subjects_code_unique' in str(exc).lower():
            raise ValueError(f'Subject code {code!r} is already assigned.') from exc
        raise ValueError(f'Could not update subject {name!r}: {exc}') from exc
