"""Shared attendance-to-schedule trust decisions for summaries and forecasts."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AttendanceLinkTrust:
    """Trust state for the optional scheduled-occurrence link on one row."""

    trusted: bool
    occurrence_id: int | None = None
    ambiguous: bool = False
    inconsistent: bool = False


def assess_attendance_link_trust(
    connection: sqlite3.Connection,
    attendance_row: Any,
) -> AttendanceLinkTrust:
    """Assess a link without changing attendance or schedule records.

    Independent manual attendance (a NULL scheduled_session_id) is not made
    suspect by this link-specific check. Linked rows must point to one active,
    unambiguous occurrence and agree with its subject, semester, kind, date,
    and resolved attendance identity. Callers apply their existing date and
    semester trust rules separately.
    """
    try:
        raw_occurrence_id = attendance_row["scheduled_session_id"]
    except (KeyError, IndexError, TypeError):
        # A caller that omitted the relation cannot prove a linked row safe.
        return AttendanceLinkTrust(False, inconsistent=True)
    if raw_occurrence_id is None:
        return AttendanceLinkTrust(True)

    try:
        occurrence_id = int(raw_occurrence_id)
    except (TypeError, ValueError, OverflowError):
        return AttendanceLinkTrust(False, inconsistent=True)

    occurrence = connection.execute(
        """SELECT id,semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,
                  status,identity_conflict
           FROM scheduled_sessions WHERE id=?""",
        (occurrence_id,),
    ).fetchone()
    if occurrence is None:
        return AttendanceLinkTrust(False, occurrence_id, inconsistent=True)

    try:
        marker = occurrence["identity_conflict"]
        is_active = occurrence["status"] == "scheduled"
        ambiguous = bool(is_active and marker == 1)
        marker_valid = isinstance(marker, int) and not isinstance(marker, bool) and marker in (0, 1)
        structurally_consistent = bool(
            is_active
            and marker_valid
            and attendance_row["session_number"] is not None
            and attendance_row["semester_id"] is not None
            and int(attendance_row["subject_id"]) == int(occurrence["subject_id"])
            and int(attendance_row["semester_id"]) == int(occurrence["semester_id"])
            and str(attendance_row["kind"]) == str(occurrence["kind"])
            and str(attendance_row["occurred_on"]) == str(occurrence["scheduled_on"])
        )
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        marker_valid = False
        ambiguous = False
        structurally_consistent = False

    # Do not rely on a single marker if the rows themselves reveal more than
    # one active candidate. This also protects reports on databases restored
    # from older or externally modified files before recovery validation runs.
    same_identity_count = connection.execute(
        """SELECT COUNT(*) FROM scheduled_sessions
           WHERE semester_id=? AND subject_id=? AND kind=? AND scheduled_on=?
             AND starts_at=? AND ends_at=? AND status='scheduled'""",
        (occurrence["semester_id"], occurrence["subject_id"], occurrence["kind"],
         occurrence["scheduled_on"], occurrence["starts_at"], occurrence["ends_at"]),
    ).fetchone()[0]
    if int(same_identity_count) > 1:
        ambiguous = True

    inconsistent = not structurally_consistent
    return AttendanceLinkTrust(
        trusted=structurally_consistent and not ambiguous,
        occurrence_id=occurrence_id,
        ambiguous=ambiguous,
        inconsistent=inconsistent,
    )
