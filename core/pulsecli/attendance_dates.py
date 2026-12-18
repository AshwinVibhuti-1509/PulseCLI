"""Strict date parsing shared by attendance entry, reporting, and recovery."""
from __future__ import annotations

from datetime import date, datetime


def parse_canonical_attendance_date(
    value: object,
    *,
    allow_future: bool = False,
    today: date | None = None,
) -> date | None:
    """Parse only canonical YYYY-MM-DD dates; return None for invalid data.

    ``date.fromisoformat`` accepts several ISO forms beyond the application's
    persisted YYYY-MM-DD representation.  The round-trip equality check keeps
    those alternate forms, whitespace, and noncanonical representations out.
    """
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.isoformat() != value:
        return None
    reference = today if today is not None else date.today()
    if not allow_future and parsed > reference:
        return None
    return parsed


def validate_completed_attendance_date(value: date | None, label: str = "Attendance date") -> date:
    """Validate a date object suitable for a newly completed attendance row."""
    if value is None:
        value = date.today()
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError(f"{label} must be a valid calendar date.")
    parsed = parse_canonical_attendance_date(value.isoformat())
    if parsed is None:
        raise ValueError(f"{label} must be a valid calendar date and cannot be in the future.")
    return parsed
