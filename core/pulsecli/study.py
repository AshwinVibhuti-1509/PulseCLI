"""Validated study sessions and Pomodoro timer helpers."""
from __future__ import annotations

import sqlite3
import time
from datetime import date, datetime, timedelta, timezone

from rich import box as rich_box
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

from pulsecli.normalization import normalize_name
from pulsecli.study_validation import measured_study_row_valid

MAX_DURATION_SECONDS = 24 * 60 * 60


def _validate_day(value: date | None) -> date:
    if value is None:
        value = date.today()
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError('Study date must be a valid calendar date.')
    try:
        result = date.fromisoformat(value.isoformat())
    except (TypeError, ValueError) as exc:
        raise ValueError('Study date must be a valid calendar date.') from exc
    if result > date.today():
        raise ValueError('Study date cannot be in the future.')
    return result


def _parse_datetime(value: str | datetime | None, label: str) -> datetime:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str):
        try:
            result = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f'{label} must be a valid ISO-8601 timestamp.') from exc
    else:
        raise ValueError(f'{label} must be a valid datetime.')
    return result


def _duration(value: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError('Study duration must be a whole number of seconds.')
    if not 1 <= value <= MAX_DURATION_SECONDS:
        raise ValueError(f'Study duration must be between 1 second and {MAX_DURATION_SECONDS} seconds (24 hours).')
    return value


def save_study_session(connection: sqlite3.Connection, topic: str, duration_seconds: int,
                       started_at: datetime, ended_at: datetime | None = None, *, now: datetime | None = None) -> int:
    """Persist a measured timer session with actual start/end timestamps."""
    clean_topic = topic.strip() if isinstance(topic, str) else ''
    if not clean_topic:
        raise ValueError('Study topic cannot be empty.')
    normalized_duration = _duration(duration_seconds)
    start = _parse_datetime(started_at, 'Study start')
    if ended_at is None:
        raise ValueError('Timer sessions require an actual end timestamp.')
    end = _parse_datetime(ended_at, 'Study end')
    if (start.tzinfo is None) != (end.tzinfo is None):
        raise ValueError('Study start and end timestamps must use the same timezone convention.')
    start_instant = start.astimezone(timezone.utc) if start.tzinfo is not None else start
    end_instant = end.astimezone(timezone.utc) if end.tzinfo is not None else end
    try:
        elapsed = (end_instant - start_instant).total_seconds()
    except TypeError as exc:
        raise ValueError('Study timestamps are not comparable.') from exc
    if elapsed < 0:
        raise ValueError('Study end timestamp cannot precede its start timestamp.')
    clock = now or (datetime.now(start.tzinfo) if start.tzinfo is not None else datetime.now())
    if (clock.tzinfo is None) != (start.tzinfo is None):
        raise ValueError('Study timestamps and validation clock must use the same timezone convention.')
    clock_instant = clock.astimezone(timezone.utc) if clock.tzinfo is not None else clock
    if start_instant > clock_instant or end_instant > clock_instant:
        raise ValueError('Measured study timestamps cannot be in the future.')
    if abs(elapsed - normalized_duration) > 2:
        raise ValueError('Timer timestamps and measured duration are inconsistent (tolerance: 2 seconds).')
    session_day = _validate_day(start.date())
    if end.date() > date.today():
        raise ValueError('Study end timestamp cannot be in the future.')
    candidate = {
        "session_date": session_day.isoformat(), "duration_seconds": normalized_duration,
        "topic": clean_topic, "entry_method": "timer",
        "started_at": start.isoformat(timespec="seconds"),
        "ended_at": end.isoformat(timespec="seconds"),
        "keys": lambda: ["session_date", "duration_seconds", "topic", "entry_method", "started_at", "ended_at"],
    }
    if not measured_study_row_valid(candidate, now=clock):
        raise ValueError("Measured study record failed shared timestamp and duration validation.")
    try:
        cursor = connection.execute(
            '''INSERT INTO study_sessions
               (topic,topic_key,duration_seconds,started_at,ended_at,session_date,entry_method)
               VALUES (?,?,?,?,?,?,'timer')''',
            (clean_topic, normalize_name(clean_topic), normalized_duration,
             start.isoformat(timespec='seconds'), end.isoformat(timespec='seconds'), session_day.isoformat()),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError(f'Study timer record violates a database constraint: {exc}') from exc
    return int(cursor.lastrowid)


def log_manual_session(connection: sqlite3.Connection, topic: str, minutes: int,
                       session_date: date | None = None) -> int:
    """Log manually estimated duration; no fabricated clock-time timestamps."""
    clean_topic = topic.strip() if isinstance(topic, str) else ''
    if not clean_topic:
        raise ValueError('Study topic cannot be empty.')
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 1440:
        raise ValueError('Manual study duration must be a whole number of minutes between 1 and 1440 (24 hours).')
    day = _validate_day(session_date)
    seconds = _duration(minutes * 60)
    candidate = {
        "session_date": day.isoformat(), "duration_seconds": seconds,
        "topic": clean_topic, "entry_method": "manual",
        "started_at": None, "ended_at": None,
        "keys": lambda: ["session_date", "duration_seconds", "topic", "entry_method", "started_at", "ended_at"],
    }
    if not measured_study_row_valid(candidate):
        raise ValueError("Manual study record failed shared duration/date validation.")
    try:
        cursor = connection.execute(
            '''INSERT INTO study_sessions
               (topic,topic_key,duration_seconds,started_at,ended_at,session_date,entry_method)
               VALUES (?,?,?,NULL,NULL,?,'manual')''',
            (clean_topic, normalize_name(clean_topic), seconds, day.isoformat()),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError(f'Manual study record violates a database constraint: {exc}') from exc
    return int(cursor.lastrowid)


def _study_row_valid(row: sqlite3.Row) -> bool:
    return measured_study_row_valid(row)


def study_data_quality(connection: sqlite3.Connection) -> dict[str, list[int]]:
    rows = connection.execute('SELECT * FROM study_sessions ORDER BY id').fetchall()
    invalid: list[int] = []
    future: list[int] = []
    future_timestamps: list[int] = []
    for row in rows:
        rid = int(row['id'])
        raw = row['session_date']
        try:
            parsed = date.fromisoformat(str(raw))
            if parsed.isoformat() != raw:
                invalid.append(rid)
            elif parsed > date.today():
                future.append(rid)
            elif not _study_row_valid(row):
                invalid.append(rid)
            if row['started_at'] is not None and row['ended_at'] is not None:
                start = datetime.fromisoformat(str(row['started_at']))
                end = datetime.fromisoformat(str(row['ended_at']))
                if (start.tzinfo is None) != (end.tzinfo is None):
                    invalid.append(rid)
                else:
                    now = datetime.now(start.tzinfo) if start.tzinfo is not None else datetime.now()
                    start_cmp = start.astimezone(timezone.utc) if start.tzinfo is not None else start
                    end_cmp = end.astimezone(timezone.utc) if end.tzinfo is not None else end
                    now_cmp = now.astimezone(timezone.utc) if now.tzinfo is not None else now
                    if start_cmp > now_cmp or end_cmp > now_cmp:
                        future_timestamps.append(rid)
        except (ValueError, TypeError, OverflowError):
            invalid.append(rid)
    return {
        'invalid_ids': sorted(set(invalid)),
        'future_ids': sorted(set(future)),
        'future_timestamp_ids': sorted(set(future_timestamps)),
    }


def study_totals_by_topic(connection: sqlite3.Connection, start_date: date, end_date: date) -> list[sqlite3.Row]:
    if not isinstance(start_date, date) or isinstance(start_date, datetime) or not isinstance(end_date, date) or isinstance(end_date, datetime) or start_date > end_date:
        raise ValueError('Study report date range is invalid.')
    rows = connection.execute('SELECT * FROM study_sessions WHERE session_date BETWEEN ? AND ?', (start_date.isoformat(), end_date.isoformat())).fetchall()
    groups: dict[str, dict[str, object]] = {}
    for row in rows:
        if not _study_row_valid(row):
            continue
        key = str(row['topic_key']) if 'topic_key' in row.keys() else normalize_name(str(row['topic']))
        group = groups.setdefault(key, {'topic': str(row['topic']), 'seconds': 0, 'sessions': 0})
        group['seconds'] = int(group['seconds']) + int(row['duration_seconds'])
        group['sessions'] = int(group['sessions']) + 1
    return [
        _dict_row(group) for group in sorted(groups.values(), key=lambda item: (-int(item['seconds']), str(item['topic']).casefold()))
    ]


class _DictRow(dict):
    """Small mapping-compatible result for grouped study summaries."""


def _dict_row(value: dict[str, object]) -> _DictRow:
    return _DictRow(value)


def study_history(connection: sqlite3.Connection, limit: int = 20) -> list[sqlite3.Row]:
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
        raise ValueError('Study history limit must be a whole number between 1 and 500.')
    return connection.execute(
        """SELECT id,topic,duration_seconds,session_date,entry_method,started_at,ended_at
           FROM study_sessions ORDER BY session_date DESC,id DESC LIMIT ?""",
        (limit,),
    ).fetchall()


def edit_study_session(connection: sqlite3.Connection, record_id: int, *, topic: str | None = None,
                       minutes: int | None = None, session_date: date | None = None) -> int:
    """Correct manual/legacy study records without falsifying measured timer data."""
    if not isinstance(record_id, int) or isinstance(record_id, bool) or record_id < 1:
        raise ValueError('Study record ID must be a positive integer.')
    row = connection.execute('SELECT * FROM study_sessions WHERE id=?', (record_id,)).fetchone()
    if row is None:
        raise ValueError(f'Study record ID {record_id} was not found.')
    updates: list[str] = []
    values: list[object] = []
    if topic is not None:
        clean_topic = topic.strip() if isinstance(topic, str) else ''
        if not clean_topic:
            raise ValueError('Study topic cannot be empty.')
        updates.extend(('topic=?', 'topic_key=?'))
        values.extend((clean_topic, normalize_name(clean_topic)))

    method = str(row['entry_method'])
    start = end = None
    if row['started_at'] is not None and row['ended_at'] is not None:
        try:
            start = datetime.fromisoformat(str(row['started_at']))
            end = datetime.fromisoformat(str(row['ended_at']))
        except ValueError as exc:
            if session_date is not None or minutes is not None:
                raise ValueError('This legacy record has invalid clock timestamps; change its topic only or delete it after review.') from exc

    if session_date is not None:
        corrected_day = _validate_day(session_date)
        if start is not None and corrected_day != start.date():
            raise ValueError('A record with clock timestamps must keep the date recorded by its start timestamp.')
        updates.append('session_date=?')
        values.append(corrected_day.isoformat())

    if minutes is not None:
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 1440:
            raise ValueError('Study duration must be a whole number of minutes between 1 and 1440.')
        if method == 'timer':
            raise ValueError('Measured timer durations cannot be manually changed.')
        new_seconds = minutes * 60
        if method == 'legacy':
            if start is None or end is None or (start.tzinfo is None) != (end.tzinfo is None):
                raise ValueError('This legacy row has no valid measured timestamps; its duration cannot be safely corrected.')
            if abs((end - start).total_seconds() - new_seconds) > 2:
                raise ValueError('The corrected duration must match the preserved legacy timestamps within 2 seconds.')
        updates.append('duration_seconds=?')
        values.append(new_seconds)

    if not updates:
        raise ValueError('No changes supplied. Use --topic, --minutes, or --date.')
    values.append(record_id)
    try:
        connection.execute(f"UPDATE study_sessions SET {', '.join(updates)} WHERE id=?", values)
    except sqlite3.IntegrityError as exc:
        raise ValueError(f'Study correction violates a database constraint: {exc}') from exc
    return record_id


def delete_study_session(connection: sqlite3.Connection, record_id: int) -> int:
    if not isinstance(record_id, int) or isinstance(record_id, bool) or record_id < 1:
        raise ValueError('Study record ID must be a positive integer.')
    cursor = connection.execute('DELETE FROM study_sessions WHERE id=?', (record_id,))
    if cursor.rowcount != 1:
        raise ValueError(f'Study record ID {record_id} was not found.')
    return record_id


def daily_study_totals(connection: sqlite3.Connection, start_date: date, end_date: date) -> dict[date, int]:
    if not isinstance(start_date, date) or isinstance(start_date, datetime) or not isinstance(end_date, date) or isinstance(end_date, datetime) or start_date > end_date:
        raise ValueError('Study report date range is invalid.')
    rows = connection.execute('SELECT * FROM study_sessions WHERE session_date BETWEEN ? AND ?', (start_date.isoformat(), end_date.isoformat())).fetchall()
    totals: dict[date, int] = {}
    for row in rows:
        if _study_row_valid(row):
            day = date.fromisoformat(str(row['session_date']))
            totals[day] = totals.get(day, 0) + int(row['duration_seconds'])
    return totals


def current_streak(connection: sqlite3.Connection, today: date | None = None) -> int:
    end = _validate_day(today)
    rows = connection.execute('SELECT * FROM study_sessions WHERE session_date<=?', (end.isoformat(),)).fetchall()
    studied = {date.fromisoformat(str(row['session_date'])) for row in rows if _study_row_valid(row)}
    streak = 0
    cursor = end
    while cursor in studied:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f'{seconds}s'
    hours, remainder = divmod(seconds, 3600)
    minutes = remainder // 60
    return f'{hours}h {minutes:02d}m' if hours else f'{minutes}m'


def _timer_panel(topic: str, elapsed: int, total: int, phase: str, *, ascii_output: bool = False) -> Panel:
    progress = min(1.0, elapsed / max(1, total))
    width = 32
    filled = int(progress * width)
    bar = '[' + '#' * filled + '-' * (width - filled) + ']'
    remaining = max(0, total - elapsed)
    minutes, seconds = divmod(remaining, 60)
    body = Text()
    body.append(f'{bar}\n', style='bold cyan')
    body.append(f'{minutes:02d}:{seconds:02d} remaining\n', style='bold white')
    body.append(f'{int(progress * 100):3d}% complete', style='green')
    separator = ' / ' if ascii_output else ' · '
    return Panel(body, title=Text(f'{phase}{separator}{topic}'), border_style='cyan', padding=(1, 2),
                 box=rich_box.ASCII if ascii_output else rich_box.ROUNDED)


def run_countdown(console: Console, label: str, seconds: int, *, ascii_output: bool = False) -> tuple[int, bool]:
    if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds < 0:
        raise ValueError('Timer duration must be a nonnegative whole number of seconds.')
    if seconds == 0:
        return 0, False
    started = time.monotonic()
    interrupted = False
    try:
        with Live(_timer_panel(label, 0, seconds, 'TIMER', ascii_output=ascii_output), console=console, refresh_per_second=4, transient=False) as live:
            while True:
                elapsed = min(seconds, int(time.monotonic() - started))
                live.update(_timer_panel(label, elapsed, seconds, 'TIMER', ascii_output=ascii_output))
                if elapsed >= seconds:
                    break
                time.sleep(min(0.25, max(0.01, seconds - (time.monotonic() - started))))
    except KeyboardInterrupt:
        interrupted = True
    return min(seconds, max(0, int(time.monotonic() - started))), interrupted


def run_pomodoro(connection: sqlite3.Connection, console: Console, topic: str,
                 focus_minutes: int = 25, break_minutes: int = 5, *, ascii_output: bool = False) -> tuple[int, bool]:
    clean_topic = topic.strip() if isinstance(topic, str) else ''
    if not clean_topic:
        raise ValueError('Study topic cannot be empty.')
    if not isinstance(focus_minutes, int) or isinstance(focus_minutes, bool) or not 1 <= focus_minutes <= 240:
        raise ValueError('Focus minutes must be a whole number between 1 and 240.')
    if not isinstance(break_minutes, int) or isinstance(break_minutes, bool) or not 0 <= break_minutes <= 60:
        raise ValueError('Break minutes must be a whole number between 0 and 60.')

    header = Text('Focus session: ', style='bold')
    header.append(clean_topic)
    header.append(f"{' / ' if ascii_output else ' · '}{focus_minutes} minutes")
    console.print(header)
    started_at = datetime.now().replace(microsecond=0)
    elapsed, interrupted = run_countdown(console, clean_topic, focus_minutes * 60, ascii_output=ascii_output)
    if elapsed > 0:
        ended_at = datetime.now().replace(microsecond=0)
        # If the wall clock moves backwards while monotonic time advances,
        # do not create a misleading measured session.
        if ended_at >= started_at and abs((ended_at - started_at).total_seconds() - elapsed) <= 2:
            save_study_session(connection, clean_topic, elapsed, started_at, ended_at)
            connection.commit()
            message = Text(f'Logged {format_duration(elapsed)} for ')
            message.append(clean_topic, style='bold')
            console.print(message)
        else:
            console.print(Text('Timer elapsed, but clock timestamps were inconsistent; no study record was saved.', style='yellow'))
    if interrupted:
        console.print(Text('Timer stopped early. The elapsed focus time was saved when timestamps were valid.', style='yellow'))
        return elapsed, True
    console.print(Text('Focus session complete.', style='bold green'))
    if break_minutes:
        console.print(Text(f'Starting a {break_minutes}-minute break. Press Ctrl+C to end it.', style='dim'))
        _, break_interrupted = run_countdown(
            console, 'Break', break_minutes * 60, ascii_output=ascii_output
        )
        if break_interrupted:
            console.print(Text('Break ended early.', style='dim'))
    return elapsed, False
