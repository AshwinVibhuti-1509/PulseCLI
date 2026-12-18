"""Versioned CSV/JSON analytics exports and safe atomic file publication."""
from __future__ import annotations

import csv
import io
import json
import os
import re
import stat
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from pulsecli import __version__
from pulsecli.database import (
    LATEST_SCHEMA_VERSION,
    PulseDatabaseError,
    _assert_safe_database_destination,
    _assert_single_link_database_file,
    _assert_not_sqlite_database_destination,
    _same_filesystem_path,
    _publication_operation_locks,
    resolve_db_path,
)

CSV_FORMAT = "pulsecli.analytics-csv"
JSON_FORMAT = "pulsecli.analytics-export"
FORMAT_VERSION = 1
CSV_MEMBERS = (
    "manifest.json", "attendance.csv", "study_sessions.csv", "subjects.csv",
    "semesters.csv", "scheduled_sessions.csv", "analytics.csv",
)
ATTENDANCE_COLUMNS = (
    "id", "subject_id", "semester_id", "kind", "status", "occurred_on",
    "session_number", "scheduled_session_id", "entry_provenance", "trust_state", "quality_reason_codes",
    "note", "created_at",
)
STUDY_COLUMNS = (
    "id", "topic", "duration_seconds", "started_at", "ended_at", "session_date",
    "entry_method", "trust_state", "quality_reason_codes", "created_at",
)
SUBJECT_COLUMNS = ("id", "name", "code", "semester_id", "created_at")
SEMESTER_COLUMNS = ("id", "name", "starts_on", "ends_on", "is_current", "created_at")
SCHEDULE_COLUMNS = (
    "id", "rule_id", "recurrence_date", "semester_id", "subject_id", "kind",
    "scheduled_on", "starts_at", "ends_at", "room", "note", "origin", "status",
    "replaces_session_id", "cancellation_reason", "identity_conflict", "trust_state",
    "quality_reason_codes", "created_at", "updated_at",
)
ANALYTICS_COLUMNS = (
    "record_type", "period_grain", "period_key", "period_start", "period_end",
    "partial_period", "current_period", "subject_id", "kind", "topic", "entry_method",
    "attended", "skipped", "completed", "attendance_percentage",
    "primary_target_percent", "primary_target_met", "secondary_target_percent",
    "secondary_target_met", "study_seconds", "study_sessions", "review_state",
    "excluded_attendance_records", "excluded_study_records", "observation_status",
    "incomplete_observation",
)


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _spreadsheet_safe(value: Any) -> str:
    """Prefix formula-like *text*; numeric fields are passed as numeric values."""
    if value is None:
        return ""
    text = str(value)
    probe = text.lstrip(" \t\r\n")
    if probe.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


def _csv_content(columns: tuple[str, ...], rows: list[Mapping[str, Any]], *, textual: set[str]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(
        buffer, fieldnames=list(columns), extrasaction="ignore",
        lineterminator="\n", quoting=csv.QUOTE_MINIMAL,
    )
    writer.writeheader()
    for row in rows:
        output: dict[str, Any] = {}
        for column in columns:
            value = row.get(column)
            if column == "quality_reason_codes" and isinstance(value, (list, tuple)):
                value = ";".join(str(item) for item in value)
            if column in textual:
                value = _spreadsheet_safe(value)
            elif value is None:
                value = ""
            elif isinstance(value, bool):
                value = "true" if value else "false"
            output[column] = value
        writer.writerow(output)
    return buffer.getvalue().encode("utf-8")


def _schedule_export_rows(snapshot: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for original in snapshot.get("scheduled_sessions", []):
        row = dict(original)
        reasons: list[str] = []
        if row.get("status") == "scheduled" and int(row.get("identity_conflict") or 0):
            reasons.append("active_duplicate_physical_identity")
            row["trust_state"] = "excluded"
        elif row.get("status") == "scheduled":
            row["trust_state"] = "trusted"
        else:
            if row.get("status") == "cancelled" and int(row.get("identity_conflict") or 0):
                reasons.append("historical_duplicate_provenance_only")
            row["trust_state"] = "informational"
        row["quality_reason_codes"] = reasons
        rows.append(row)
    return rows


def _analytics_csv_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def summary_row(record_type: str, subject_id: Any, kind: str, summary: Mapping[str, Any]) -> None:
        rows.append({
            "record_type": record_type, "period_grain": "summary", "period_key": "all",
            "subject_id": subject_id, "kind": kind, "attended": summary["attended"],
            "skipped": summary["skipped"], "completed": summary["completed"],
            "attendance_percentage": summary["attendance_percentage"],
            "primary_target_percent": summary["primary_target_percent"],
            "primary_target_met": summary["primary_target_met"],
            "secondary_target_percent": summary["secondary_target_percent"],
            "secondary_target_met": summary["secondary_target_met"],
            "review_state": summary["state"],
            "excluded_attendance_records": summary["excluded_count"],
            "excluded_study_records": "",
        })

    attendance = report["attendance"]
    summary_row("overall", "", "overall", attendance["overall"])
    for kind in ("class", "lab"):
        summary_row("category", "", kind, attendance["by_kind"][kind])
    for subject in attendance["subjects"]:
        for kind in ("overall", "class", "lab"):
            summary_row("subject", subject["subject_id"], kind, subject[kind])
    study = report["study"]
    if not study.get("available"):
        rows.append({
            "record_type": "study_summary", "period_grain": "semester_date_window",
            "period_key": "study_unavailable", "review_state": "UNAVAILABLE",
        })
    else:
        rows.append({
            "record_type": "study_summary", "period_grain": "semester_date_window",
            "period_key": "study_total", "entry_method": "all",
            "study_seconds": study["summary"]["duration_seconds"],
            "study_sessions": study["summary"]["sessions"],
            "review_state": study["state"],
            # Unplaceable malformed-date rows are a subset of excluded study
            # records, not an additional population; do not double-count them.
            "excluded_study_records": len(study.get("excluded_records", [])),
        })
        for method in ("timer", "manual", "legacy_or_unknown"):
            totals = study["entry_methods"][method]
            rows.append({
                "record_type": "study_method", "period_grain": "semester_date_window",
                "period_key": method, "entry_method": method,
                "study_seconds": totals["duration_seconds"], "study_sessions": totals["sessions"],
                "review_state": study["state"],
            })
        for topic in study.get("topics", []):
            rows.append({
                "record_type": "study_topic", "period_grain": "semester_date_window",
                "period_key": "topic", "topic": topic["topic"],
                "study_seconds": topic["duration_seconds"], "study_sessions": topic["sessions"],
                "review_state": study["state"],
            })
    for grain in ("daily", "weekly", "monthly"):
        for bucket in report["trends"].get(grain, []):
            rows.append({
                "record_type": "period", "period_grain": grain,
                "period_key": bucket["key"], "period_start": bucket["period_start"],
                "period_end": bucket["period_end"], "partial_period": bucket["partial"],
                "current_period": bucket["current"],
                "observation_status": bucket["observation_status"],
                "incomplete_observation": bucket["incomplete_observation"], "kind": "overall",
                "attended": bucket["attended"], "skipped": bucket["skipped"],
                "completed": bucket["completed"], "study_seconds": bucket["study_seconds"],
                "study_sessions": bucket["study_sessions"],
                "review_state": "DATA REVIEW" if bucket["excluded_attendance_records"] or bucket["excluded_study_records"] else "OK",
                "excluded_attendance_records": bucket["excluded_attendance_records"],
                "excluded_study_records": bucket["excluded_study_records"],
            })
    return rows


def build_csv_bundle(
    snapshot: Mapping[str, Any], report: Mapping[str, Any], *, include_notes: bool = False
) -> bytes:
    attendance_rows: list[dict[str, Any]] = []
    for original in snapshot.get("attendance", []):
        row = dict(original)
        row["quality_reason_codes"] = list(row.get("quality_reason_codes", []))
        row["entry_provenance"] = "scheduled_linked" if row.get("scheduled_session_id") is not None else "unknown"
        row["note"] = row.get("note", "") if include_notes else ""
        attendance_rows.append(row)
    study_rows = []
    for original in snapshot.get("study_sessions", []):
        row = dict(original)
        row["quality_reason_codes"] = list(row.get("quality_reason_codes", []))
        study_rows.append(row)
    subject_rows = [dict(row) for row in snapshot.get("subjects", [])]
    semester_rows = [dict(snapshot["semester"])]
    schedule_rows = _schedule_export_rows(snapshot)
    if not include_notes:
        for row in schedule_rows:
            row["note"] = ""
            row["cancellation_reason"] = ""
    analytics_rows = _analytics_csv_rows(report)

    payloads = {
        "attendance.csv": _csv_content(ATTENDANCE_COLUMNS, attendance_rows, textual={"kind", "status", "occurred_on", "quality_reason_codes", "note", "created_at"}),
        "study_sessions.csv": _csv_content(STUDY_COLUMNS, study_rows, textual={"topic", "started_at", "ended_at", "session_date", "entry_method", "quality_reason_codes", "created_at"}),
        "subjects.csv": _csv_content(SUBJECT_COLUMNS, subject_rows, textual={"name", "code", "created_at"}),
        "semesters.csv": _csv_content(SEMESTER_COLUMNS, semester_rows, textual={"name", "starts_on", "ends_on", "created_at"}),
        "scheduled_sessions.csv": _csv_content(SCHEDULE_COLUMNS, schedule_rows, textual={"recurrence_date", "kind", "scheduled_on", "starts_at", "ends_at", "room", "note", "origin", "status", "cancellation_reason", "quality_reason_codes", "created_at", "updated_at"}),
        "analytics.csv": _csv_content(ANALYTICS_COLUMNS, analytics_rows, textual={"record_type", "period_grain", "period_key", "period_start", "period_end", "kind", "review_state"}),
    }
    columns = {
        "attendance.csv": list(ATTENDANCE_COLUMNS),
        "study_sessions.csv": list(STUDY_COLUMNS),
        "subjects.csv": list(SUBJECT_COLUMNS),
        "semesters.csv": list(SEMESTER_COLUMNS),
        "scheduled_sessions.csv": list(SCHEDULE_COLUMNS),
        "analytics.csv": list(ANALYTICS_COLUMNS),
    }
    file_contracts: dict[str, dict[str, Any]] = {}
    for name, data in payloads.items():
        parsed_rows = list(csv.reader(io.StringIO(data.decode("utf-8"), newline="")))
        file_contracts[name] = {"rows": max(0, len(parsed_rows) - 1), "columns": columns[name]}
    manifest = {
        "format": CSV_FORMAT,
        "format_version": FORMAT_VERSION,
        "application_version": __version__,
        "schema_version": int(LATEST_SCHEMA_VERSION),
        "generated_at": report["generated_at"],
        "scope": dict(report["scope"]),
        "notes_included": bool(include_notes),
        "encoding": "UTF-8",
        "newline": "LF",
        "spreadsheet_text_safety": "Formula-like textual fields beginning with =, +, -, or @ after leading whitespace are prefixed with an apostrophe; numeric fields are unchanged and original text remains in JSON.",
        "files": file_contracts,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr("manifest.json", _json_bytes(manifest))
        for name in CSV_MEMBERS[1:]:
            archive.writestr(name, payloads[name])
    return buffer.getvalue()


def build_json_export(
    snapshot: Mapping[str, Any], report: Mapping[str, Any], *, include_notes: bool = False
) -> dict[str, Any]:
    attendance_records = []
    for original in snapshot.get("attendance", []):
        row = dict(original)
        row["entry_provenance"] = "scheduled_linked" if row.get("scheduled_session_id") is not None else "unknown"
        if not include_notes:
            row.pop("note", None)
        attendance_records.append(row)
    study_records = [dict(row) for row in snapshot.get("study_sessions", [])]
    scheduled = []
    for row in _schedule_export_rows(snapshot):
        item = dict(row)
        if not include_notes:
            item.pop("note", None)
            item.pop("cancellation_reason", None)
        scheduled.append(item)
    return {
        "format": JSON_FORMAT,
        "format_version": FORMAT_VERSION,
        "application_version": __version__,
        "schema_version": int(LATEST_SCHEMA_VERSION),
        "generated_at": report["generated_at"],
        "scope": dict(report["scope"]),
        "analytics": report,
        "data_quality": dict(report["data_quality"]),
        "records": {
            "subjects": [dict(row) for row in snapshot.get("subjects", [])],
            "semesters": [dict(snapshot["semester"])],
            "attendance": attendance_records,
            "study_sessions": study_records,
            "scheduled_sessions": scheduled,
            "study_unplaceable": [dict(row) for row in snapshot.get("study_unplaceable", [])],
        },
        "privacy": {"notes_included": bool(include_notes), "database_restore_supported": False},
    }


def validate_json_export(document: Mapping[str, Any]) -> None:
    """Validate the public v1 envelope and record collection shapes.

    This validates an analytics interchange document only; it is deliberately
    not a database restore or import authorization path.
    """
    if not isinstance(document, Mapping):
        raise ValueError("JSON export must be an object.")
    if document.get("format") != JSON_FORMAT:
        raise ValueError("Unsupported JSON export format identifier.")
    version = document.get("format_version")
    if type(version) is not int or version != FORMAT_VERSION:
        raise ValueError(f"Unsupported analytics JSON format version: {version!r}.")
    required = {"format", "format_version", "application_version", "schema_version", "generated_at", "scope", "analytics", "data_quality", "records"}
    missing = required - set(document)
    if missing:
        raise ValueError("JSON export is missing required sections: " + ", ".join(sorted(missing)))
    if not isinstance(document.get("application_version"), str) or not document["application_version"].strip():
        raise ValueError("JSON export application_version must be a non-empty string.")
    if type(document.get("schema_version")) is not int or document["schema_version"] < 1:
        raise ValueError("JSON export schema_version must be a positive integer.")
    if not isinstance(document.get("generated_at"), str) or not document["generated_at"].strip():
        raise ValueError("JSON export generated_at must be a non-empty timestamp string.")
    for key in ("scope", "analytics", "data_quality"):
        if not isinstance(document.get(key), Mapping):
            raise ValueError(f"JSON export {key} section must be an object.")
    if not isinstance(document.get("records"), Mapping):
        raise ValueError("JSON export records section must be an object.")
    required_record_lists = ("subjects", "semesters", "attendance", "study_sessions", "scheduled_sessions")
    for key in (*required_record_lists, "study_unplaceable"):
        if key in document["records"] and not isinstance(document["records"][key], list):
            raise ValueError(f"JSON export records.{key} must be an array.")
    for key in required_record_lists:
        if key not in document["records"]:
            raise ValueError(f"JSON export is missing records.{key}.")
        for index, row in enumerate(document["records"][key]):
            if not isinstance(row, Mapping):
                raise ValueError(f"JSON export records.{key}[{index}] must be an object.")


def serialize_json_export(snapshot: Mapping[str, Any], report: Mapping[str, Any], *, include_notes: bool = False) -> bytes:
    return _json_bytes(build_json_export(snapshot, report, include_notes=include_notes))


def _validate_output_destination(
    destination: Path | str,
    active_database: Path | str,
    *,
    overwrite: bool,
) -> Path:
    requested = Path(destination).expanduser()
    if requested.is_symlink():
        raise PulseDatabaseError("Refusing a symbolic-link export destination; choose a direct file path.")
    target = requested.resolve()
    active = resolve_db_path(active_database).resolve()
    _assert_safe_database_destination(target)
    if _same_filesystem_path(target, active):
        raise PulseDatabaseError("Export destination aliases the active academic database; choose a separate path.")
    if target.exists():
        if not target.is_file():
            raise PulseDatabaseError("Export destination must be a regular file.")
        _assert_single_link_database_file(target, "Export destination")
        _assert_not_sqlite_database_destination(target)
        if not overwrite:
            raise PulseDatabaseError(f"Export destination already exists: '{target}'. Use --overwrite to replace it.")
    return target


def publish_bytes_atomically(
    payload: bytes,
    destination: Path | str,
    active_database: Path | str,
    *,
    overwrite: bool = False,
) -> Path:
    requested = Path(destination).expanduser()
    with _publication_operation_locks(active_database, requested) as locked_target:
        target = _validate_output_destination(requested, active_database, overwrite=overwrite)
        if target != locked_target:
            raise PulseDatabaseError("Publication destination identity changed during validation.")
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, raw_temp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        temp = Path(raw_temp)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            # Recheck destination identity and content while holding both path locks.
            revalidated = _validate_output_destination(requested, active_database, overwrite=overwrite)
            if revalidated != target:
                raise PulseDatabaseError("Publication destination identity changed before replacement.")
            if overwrite:
                os.replace(temp, target)
            else:
                try:
                    os.link(temp, target)
                except FileExistsError as exc:
                    raise PulseDatabaseError(f"Export destination already exists: '{target}'.") from exc
                except OSError as exc:
                    raise PulseDatabaseError(f"Atomic no-overwrite publication is unsupported for '{target}': {exc}") from exc
                temp.unlink()
            return target
        except Exception:
            temp.unlink(missing_ok=True)
            raise


def publish_file_atomically(
    prepared_file: Path | str,
    destination: Path | str,
    active_database: Path | str,
    *,
    overwrite: bool = False,
) -> Path:
    """Atomically publish a prepared file under coordinated source/destination locks."""
    requested_source = Path(prepared_file).expanduser()
    if requested_source.is_symlink():
        raise PulseDatabaseError("Prepared export must be a regular non-symlink file.")
    source = requested_source.resolve()
    if not source.is_file():
        raise PulseDatabaseError("Prepared export must be a regular non-symlink file.")
    _assert_single_link_database_file(source, "Prepared export")
    requested_target = Path(destination).expanduser()
    with _publication_operation_locks(active_database, requested_target) as locked_target:
        target = _validate_output_destination(requested_target, active_database, overwrite=overwrite)
        if target != locked_target:
            raise PulseDatabaseError("Publication destination identity changed during validation.")
        if source == target or _same_filesystem_path(source, target):
            raise PulseDatabaseError("Prepared file and publication destination must be different files.")
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.stat().st_dev != target.parent.stat().st_dev:
            raise PulseDatabaseError("Atomic publication requires the prepared file and destination to be on the same filesystem.")
        # Revalidate immediately before atomic replacement/link creation.
        revalidated = _validate_output_destination(requested_target, active_database, overwrite=overwrite)
        if revalidated != target:
            raise PulseDatabaseError("Publication destination identity changed before replacement.")
        try:
            if overwrite:
                os.replace(source, target)
            else:
                os.link(source, target)
                source.unlink()
        except FileExistsError as exc:
            raise PulseDatabaseError(f"Export destination already exists: '{target}'.") from exc
        except OSError as exc:
            raise PulseDatabaseError(f"Atomic publication failed for '{target}': {exc}") from exc
        return target

