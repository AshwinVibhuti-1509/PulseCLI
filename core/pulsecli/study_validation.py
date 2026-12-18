"""Shared measured-study record invariants; no database imports."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Mapping, Any

MAX_DURATION_SECONDS = 86400
ELAPSED_TOLERANCE_SECONDS = 2


def measured_study_row_valid(row: Mapping[str, Any], *, now: datetime | None = None) -> bool:
    """Validate a timer/manual/legacy study row.

    Legacy rows are checked with the same measured invariants when timestamps
    exist; callers may quarantine invalid legacy rows instead of rejecting the DB.
    """
    try:
        raw_day = row["session_date"]
        day = date.fromisoformat(str(raw_day))
        if day.isoformat() != raw_day or day > (now.date() if now else date.today()):
            return False
        duration = row["duration_seconds"]
        if not isinstance(duration, int) or isinstance(duration, bool) or not 1 <= duration <= MAX_DURATION_SECONDS:
            return False
        if not str(row["topic"]).strip():
            return False
        method = str(row["entry_method"]) if "entry_method" in row.keys() else "legacy"
        start_raw, end_raw = row["started_at"], row["ended_at"]
        if method == "manual":
            return start_raw is None and end_raw is None
        if method not in {"timer", "legacy"}:
            return False
        if not start_raw or not end_raw:
            return False
        start = datetime.fromisoformat(str(start_raw))
        end = datetime.fromisoformat(str(end_raw))
        if (start.tzinfo is None) != (end.tzinfo is None):
            return False
        if start.tzinfo is not None:
            start_cmp = start.astimezone(timezone.utc)
            end_cmp = end.astimezone(timezone.utc)
            now_cmp = (now or datetime.now(timezone.utc))
            if now_cmp.tzinfo is None:
                return False
            now_cmp = now_cmp.astimezone(timezone.utc)
        else:
            start_cmp, end_cmp = start, end
            now_cmp = now or datetime.now()
            if now_cmp.tzinfo is not None:
                return False
        elapsed = (end_cmp - start_cmp).total_seconds()
        return (
            start_cmp <= now_cmp and end_cmp <= now_cmp and elapsed >= 0
            and abs(elapsed - duration) <= ELAPSED_TOLERANCE_SECONDS
            and start.date() == day
        )
    except (ValueError, TypeError, OverflowError, KeyError):
        return False
