"""Read-only timetable occurrence projections for terminal views."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from pulsecli.timetable import scheduled_sessions
from pulsecli.timetable_validation import parse_date_input


def week_sessions(connection: sqlite3.Connection, reference: date | str | None = None) -> list[sqlite3.Row]:
    day = parse_date_input(reference if reference is not None else date.today(), "Week reference date")
    monday = day - timedelta(days=day.weekday())
    sunday = monday + timedelta(days=6)
    return scheduled_sessions(connection, starts_on=monday, ends_on=sunday)


def calendar_sessions(
    connection: sqlite3.Connection, year: int, month: int,
    *, semester_id: int | None = None,
) -> list[sqlite3.Row]:
    if not isinstance(year, int) or isinstance(year, bool) or not 1 <= year <= 9999:
        raise ValueError("Calendar year must be a whole number from 1 to 9999.")
    if not isinstance(month, int) or isinstance(month, bool) or not 1 <= month <= 12:
        raise ValueError("Calendar month must be a whole number from 1 to 12.")
    first = date(year, month, 1)
    if month == 12:
        next_month = date(year + 1, 1, 1) if year < 9999 else date.max
    else:
        next_month = date(year, month + 1, 1)
    last = next_month - timedelta(days=1)
    return scheduled_sessions(connection, semester_id=semester_id, starts_on=first, ends_on=last)
