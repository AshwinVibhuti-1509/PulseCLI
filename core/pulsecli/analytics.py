"""Pure M03 analytics aggregation; deliberately independent of SQLite and Rich."""
from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping

MAX_ANALYTICS_RANGE_DAYS = 3660


def _whole_date(value: object, label: str) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError(f"{label} must be a calendar date.")
    return value


def _canonical_iso_date(value: object, label: str) -> date:
    if not isinstance(value, str):
        raise ValueError(f"{label} must use canonical YYYY-MM-DD format.")
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be a valid canonical YYYY-MM-DD date.") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{label} must use canonical YYYY-MM-DD format.")
    return parsed


def validate_date_range(
    date_from: date | None,
    date_through: date | None,
    *,
    semester_start: str | None = None,
    semester_end: str | None = None,
    maximum_days: int = MAX_ANALYTICS_RANGE_DAYS,
) -> tuple[date | None, date | None]:
    if type(maximum_days) is not int or maximum_days < 1:
        raise ValueError("maximum_days must be a positive integer.")
    if (date_from is None) != (date_through is None):
        raise ValueError("Provide both --from and --through date range endpoints.")

    semester_bounds: tuple[date, date] | None = None
    if semester_start is not None or semester_end is not None:
        if semester_start is None or semester_end is None:
            raise ValueError("Semester date boundaries are incomplete; supply an explicit --from and --through range.")
        sem_first = _canonical_iso_date(semester_start, "Semester start")
        sem_last = _canonical_iso_date(semester_end, "Semester end")
        if sem_first > sem_last:
            raise ValueError("Semester date boundaries are invalid or noncanonical.")
        semester_bounds = (sem_first, sem_last)

    if date_from is None:
        if semester_bounds is None:
            return None, None
        first, last = semester_bounds
    else:
        first = _whole_date(date_from, "Start date")
        last = _whole_date(date_through, "End date")
        if first > last:
            raise ValueError("Start date must not be after end date.")

    # Apply the same inclusive limit whether the dates came from explicit
    # flags or were inherited from a semester's stored date boundaries.
    inclusive_days = (last - first).days + 1
    if inclusive_days > maximum_days:
        raise ValueError(f"Analytics date ranges cannot exceed {maximum_days} inclusive days.")
    if semester_bounds is not None and (first < semester_bounds[0] or last > semester_bounds[1]):
        raise ValueError("Analytics date range must remain within the selected semester boundaries.")
    return first, last


def _period_bounds(date_from: date, date_through: date, grain: str) -> list[dict[str, Any]]:
    if not isinstance(date_from, date) or isinstance(date_from, datetime):
        raise ValueError("Period start must be a calendar date.")
    if not isinstance(date_through, date) or isinstance(date_through, datetime):
        raise ValueError("Period end must be a calendar date.")
    if date_from > date_through:
        raise ValueError("Period start must not be after period end.")

    if grain == "daily":
        result: list[dict[str, Any]] = []
        current = date_from
        while True:
            result.append({
                "key": current.isoformat(), "period_start": current.isoformat(),
                "period_end": current.isoformat(), "partial": False,
                "current": False, "observation_status": "complete",
                "incomplete_observation": False,
            })
            if current == date_through:
                break
            current += timedelta(days=1)
        return result

    if grain == "weekly":
        offset = date_from.weekday()
        first_monday = date_from - timedelta(days=offset)
        result = []
        current = first_monday
        while current <= date_through:
            remaining = (date.max - current).days
            last_day = date.max if remaining < 6 else current + timedelta(days=6)
            iso = current.isocalendar()
            result.append({
                "key": f"{iso.year:04d}-W{iso.week:02d}",
                "period_start": current.isoformat(),
                "period_end": last_day.isoformat(),
                "partial": current < date_from or last_day > date_through,
                "current": False, "observation_status": "complete",
                "incomplete_observation": False,
            })
            if (date.max - current).days < 7:
                break
            current += timedelta(days=7)
        return result

    if grain == "monthly":
        current = date(date_from.year, date_from.month, 1)
        result = []
        while current <= date_through:
            last_day_num = calendar.monthrange(current.year, current.month)[1]
            last_day = date(current.year, current.month, last_day_num)
            result.append({
                "key": current.strftime("%Y-%m"),
                "period_start": current.isoformat(),
                "period_end": last_day.isoformat(),
                "partial": current < date_from or last_day > date_through,
                "current": False, "observation_status": "complete",
                "incomplete_observation": False,
            })
            if current.year == 9999 and current.month == 12:
                break
            if current.month == 12:
                current = date(current.year + 1, 1, 1)
            else:
                current = date(current.year, current.month + 1, 1)
        return result
    raise ValueError("Period grain must be daily, weekly, or monthly.")


def _period_bucket_key(day: date, grain: str) -> str:
    if grain == "daily":
        return day.isoformat()
    if grain == "weekly":
        iso = day.isocalendar()
        return f"{iso.year:04d}-W{iso.week:02d}"
    return day.strftime("%Y-%m")


def _summary(
    rows: Iterable[Mapping[str, Any]], *, primary_target: int, secondary_target: int
) -> dict[str, Any]:
    selected = list(rows)
    trusted = [row for row in selected if row.get("trust_state") == "trusted"]
    excluded = [row for row in selected if row.get("trust_state") != "trusted"]
    attended = sum(1 for row in trusted if row.get("status") == "attended")
    skipped = sum(1 for row in trusted if row.get("status") == "skipped")
    completed = attended + skipped
    return {
        "attended": attended,
        "skipped": skipped,
        "completed": completed,
        "attendance_percentage": (attended * 100.0 / completed) if completed else None,
        "primary_target_percent": primary_target,
        "primary_target_met": (attended * 100 >= primary_target * completed) if completed else None,
        "secondary_target_percent": secondary_target,
        "secondary_target_met": (attended * 100 >= secondary_target * completed) if completed else None,
        "trusted_record_ids": [int(row["id"]) for row in trusted],
        "excluded_record_ids": [int(row["id"]) for row in excluded],
        "excluded_count": len(excluded),
        "state": "DATA REVIEW" if excluded else ("NO DATA" if completed == 0 else "OK"),
    }


def _period_aggregates(
    attendance: list[dict[str, Any]],
    study: list[dict[str, Any]],
    date_from: date | None,
    date_through: date | None,
    *,
    as_of: date,
) -> dict[str, list[dict[str, Any]]]:
    if date_from is None or date_through is None:
        return {"daily": [], "weekly": [], "monthly": []}
    result: dict[str, list[dict[str, Any]]] = {}
    for grain in ("daily", "weekly", "monthly"):
        buckets = _period_bounds(date_from, date_through, grain)
        by_key = {bucket["key"]: bucket for bucket in buckets}
        for bucket in buckets:
            bucket.update({
                "attended": 0, "skipped": 0, "completed": 0,
                "study_seconds": 0, "study_sessions": 0,
                "timer_seconds": 0, "timer_sessions": 0,
                "manual_estimate_seconds": 0, "manual_estimate_sessions": 0,
                "legacy_study_seconds": 0, "legacy_study_sessions": 0,
                "excluded_attendance_records": 0, "excluded_study_records": 0,
            })
            period_start = date.fromisoformat(bucket["period_start"])
            period_end = date.fromisoformat(bucket["period_end"])
            current = date_from <= as_of <= date_through and period_start <= as_of <= period_end
            bucket["current"] = current
            if period_start > as_of:
                bucket["observation_status"] = "future"
            elif period_end < as_of:
                bucket["observation_status"] = "complete"
            else:
                bucket["observation_status"] = "in_progress"
            # partial remains exclusively a selected-range boundary marker.
            # This separate flag marks unfinished current week/month periods.
            bucket["incomplete_observation"] = (
                current and grain in {"weekly", "monthly"} and as_of < period_end
            )

        for row in attendance:
            raw = row.get("occurred_on") if row.get("occurred_on") is not None else row.get("parsed_date")
            try:
                if not isinstance(raw, str):
                    continue
                day = date.fromisoformat(raw)
                if day.isoformat() != raw or not date_from <= day <= date_through:
                    continue
            except (TypeError, ValueError, OverflowError):
                continue
            bucket = by_key.get(_period_bucket_key(day, grain))
            if bucket is None:
                continue
            if row.get("trust_state") == "trusted":
                if row.get("status") == "attended":
                    bucket["attended"] += 1
                elif row.get("status") == "skipped":
                    bucket["skipped"] += 1
                bucket["completed"] = bucket["attended"] + bucket["skipped"]
            else:
                bucket["excluded_attendance_records"] += 1

        for row in study:
            raw = row.get("session_date") if row.get("session_date") is not None else row.get("parsed_date")
            try:
                if not isinstance(raw, str):
                    continue
                day = date.fromisoformat(raw)
                if day.isoformat() != raw or not date_from <= day <= date_through:
                    continue
            except (TypeError, ValueError, OverflowError):
                continue
            bucket = by_key.get(_period_bucket_key(day, grain))
            if bucket is None:
                continue
            if row.get("trust_state") == "trusted":
                seconds = int(row["duration_seconds"])
                bucket["study_seconds"] += seconds
                bucket["study_sessions"] += 1
                method = row.get("entry_method")
                if method == "timer":
                    bucket["timer_seconds"] += seconds
                    bucket["timer_sessions"] += 1
                elif method == "manual":
                    bucket["manual_estimate_seconds"] += seconds
                    bucket["manual_estimate_sessions"] += 1
                else:
                    bucket["legacy_study_seconds"] += seconds
                    bucket["legacy_study_sessions"] += 1
            else:
                bucket["excluded_study_records"] += 1
        result[grain] = buckets
    return result


def build_analytics(
    snapshot: Mapping[str, Any],
    *,
    date_from: date | None,
    date_through: date | None,
) -> dict[str, Any]:
    """Aggregate a fully materialized snapshot without querying or writing data."""
    attendance = list(snapshot.get("attendance", []))
    subjects = list(snapshot.get("subjects", []))
    study = list(snapshot.get("study_sessions", []))
    semester = dict(snapshot["semester"])
    as_of = date.fromisoformat(str(snapshot["as_of"]))

    targets = dict(snapshot.get("attendance_targets", {"primary": 85, "secondary": 75}))
    primary_target, secondary_target = int(targets["primary"]), int(targets["secondary"])
    overall = _summary(attendance, primary_target=primary_target, secondary_target=secondary_target)
    by_kind = {
        kind: _summary((row for row in attendance if row.get("kind") == kind),
                       primary_target=primary_target, secondary_target=secondary_target)
        for kind in ("class", "lab")
    }
    subject_rows: list[dict[str, Any]] = []
    for subject in sorted(subjects, key=lambda item: (str(item["name"]).casefold(), int(item["id"]))):
        sid = int(subject["id"])
        selected = [row for row in attendance if int(row["subject_id"]) == sid]
        subject_rows.append({
            "subject_id": sid,
            "subject_name": str(subject["name"]),
            "code": subject.get("code"),
            "overall": _summary(selected, primary_target=primary_target, secondary_target=secondary_target),
            "class": _summary((row for row in selected if row.get("kind") == "class"),
                              primary_target=primary_target, secondary_target=secondary_target),
            "lab": _summary((row for row in selected if row.get("kind") == "lab"),
                            primary_target=primary_target, secondary_target=secondary_target),
        })

    trusted_study = [row for row in study if row.get("trust_state") == "trusted"]
    excluded_study = [row for row in study if row.get("trust_state") != "trusted"]
    method_totals: dict[str, dict[str, int]] = {
        "timer": {"duration_seconds": 0, "sessions": 0},
        "manual": {"duration_seconds": 0, "sessions": 0},
        "legacy_or_unknown": {"duration_seconds": 0, "sessions": 0},
    }
    topic_totals: dict[str, dict[str, Any]] = {}
    for row in trusted_study:
        seconds = int(row["duration_seconds"])
        method = row.get("entry_method")
        method_key = method if method in {"timer", "manual"} else "legacy_or_unknown"
        method_totals[method_key]["duration_seconds"] += seconds
        method_totals[method_key]["sessions"] += 1
        topic_key = str(row.get("topic_key") or row.get("topic") or "")
        group = topic_totals.setdefault(topic_key, {
            "topic": str(row.get("topic") or ""), "duration_seconds": 0, "sessions": 0,
            "entry_methods": {"timer": 0, "manual": 0, "legacy_or_unknown": 0},
        })
        group["duration_seconds"] += seconds
        group["sessions"] += 1
        group["entry_methods"][method_key] += 1
    topic_rows = sorted(topic_totals.values(), key=lambda item: (-item["duration_seconds"], item["topic"].casefold()))

    attendance_excluded = [
        {
            "record_id": int(row["id"]),
            "subject_id": int(row["subject_id"]),
            "kind": row.get("kind"),
            "scheduled_occurrence_id": row.get("scheduled_occurrence_id"),
            "reason_codes": list(row.get("quality_reason_codes", [])),
        }
        for row in attendance if row.get("trust_state") != "trusted"
    ]
    study_excluded = [
        {"record_id": int(row["id"]), "reason_codes": list(row.get("quality_reason_codes", []))}
        for row in excluded_study
    ]
    attendance_outside_range_ids: list[int] = []
    attendance_unplaceable_date_ids: list[int] = []
    study_outside_range_ids: list[int] = []
    study_unplaceable_date_ids: list[int] = []
    if date_from is not None and date_through is not None:
        for row in attendance:
            if row.get("trust_state") == "trusted":
                continue
            raw = row.get("occurred_on")
            try:
                parsed = date.fromisoformat(raw) if isinstance(raw, str) else None
                if parsed is None or parsed.isoformat() != raw:
                    attendance_unplaceable_date_ids.append(int(row["id"]))
                elif not date_from <= parsed <= date_through:
                    attendance_outside_range_ids.append(int(row["id"]))
            except (TypeError, ValueError, OverflowError):
                attendance_unplaceable_date_ids.append(int(row["id"]))
        for row in excluded_study:
            raw = row.get("session_date")
            try:
                parsed = date.fromisoformat(raw) if isinstance(raw, str) else None
                if parsed is None or parsed.isoformat() != raw:
                    study_unplaceable_date_ids.append(int(row["id"]))
                elif not date_from <= parsed <= date_through:
                    study_outside_range_ids.append(int(row["id"]))
            except (TypeError, ValueError, OverflowError):
                study_unplaceable_date_ids.append(int(row["id"]))
    unplaceable = list(snapshot.get("study_unplaceable", []))
    schedule_quality = dict(snapshot.get("schedule_quality", {}))
    schedule_issues = {
        key: list(value) for key, value in schedule_quality.items()
        if value and key != "generation_coverage"
    }
    coverage = dict(schedule_quality.get("generation_coverage", {}))

    # Resolve schedule-quality IDs back to occurrence attributes so review is
    # applied only to the matching subject/category, not to unrelated scopes.
    issue_ids = set()
    for key in ("past_scheduled_without_outcome_ids", "pending_today_occurrence_ids", "active_duplicate_occurrence_ids"):
        issue_ids.update(int(value) for value in schedule_quality.get(key, []))
    schedule_by_id = {int(row["id"]): row for row in snapshot.get("scheduled_sessions", [])}
    schedule_scope_quality: dict[str, Any] = {"overall": sorted(issue_ids), "by_kind": {}, "by_subject": {}}
    for scoped_kind in ("class", "lab"):
        schedule_scope_quality["by_kind"][scoped_kind] = sorted(
            occurrence_id for occurrence_id in issue_ids
            if occurrence_id in schedule_by_id and schedule_by_id[occurrence_id].get("kind") == scoped_kind
        )
    for subject in subjects:
        sid = int(subject["id"])
        selected_ids = [occurrence_id for occurrence_id in issue_ids
                        if occurrence_id in schedule_by_id and int(schedule_by_id[occurrence_id]["subject_id"]) == sid]
        by_subject = {"overall": sorted(selected_ids)}
        for scoped_kind in ("class", "lab"):
            by_subject[scoped_kind] = sorted(
                occurrence_id for occurrence_id in selected_ids
                if schedule_by_id[occurrence_id].get("kind") == scoped_kind
            )
        schedule_scope_quality["by_subject"][str(sid)] = by_subject

    attendance_state = "DATA REVIEW" if attendance_excluded or issue_ids else ("NO DATA" if overall["completed"] == 0 else "OK")
    coverage_overall = dict(coverage.get("overall", {}))
    if coverage_overall and not coverage_overall.get("complete", False):
        attendance_state = "DATA REVIEW"
    # Keep the displayed overall summary state consistent with the broader
    # attendance decision, including schedule coverage and unrecorded sessions.
    overall["state"] = attendance_state
    category_states: dict[str, str] = {}
    for kind in ("class", "lab"):
        value = by_kind[kind]
        cov = dict(coverage.get("by_kind", {}).get(kind, {}))
        schedule_ids = schedule_scope_quality["by_kind"].get(kind, [])
        category_states[kind] = (
            "DATA REVIEW" if value["excluded_count"] or schedule_ids or (cov and not cov.get("complete", False))
            else ("NO DATA" if value["completed"] == 0 else "OK")
        )
        value["state"] = category_states[kind]
    subject_scope_states: dict[str, dict[str, str]] = {}
    for subject in subject_rows:
        sid = str(subject["subject_id"])
        cov_subject = dict(coverage.get("by_subject", {}).get(sid, {}))
        states: dict[str, str] = {}
        for scope_name in ("overall", "class", "lab"):
            summary = subject[scope_name]
            cov = dict(cov_subject.get(scope_name, {}))
            schedule_ids = schedule_scope_quality["by_subject"].get(sid, {}).get(scope_name, [])
            states[scope_name] = (
                "DATA REVIEW" if summary["excluded_count"] or schedule_ids or (cov and not cov.get("complete", False))
                else ("NO DATA" if summary["completed"] == 0 else "OK")
            )
            summary["state"] = states[scope_name]
        subject_scope_states[sid] = states

    study_available = date_from is not None and date_through is not None
    study_unavailable_reason = None if study_available else (
        "The selected semester has no dated boundaries. Supply both --from and --through to attribute study activity to a calendar window."
    )
    if not study_available:
        trusted_study = []
        excluded_study = []
        study_state = "UNAVAILABLE"
        study_summary = {
            "duration_seconds": 0, "sessions": 0,
            "timer_duration_seconds": 0, "timer_sessions": 0,
            "manual_estimate_duration_seconds": 0, "manual_estimate_sessions": 0,
            "legacy_or_unknown_duration_seconds": 0, "legacy_or_unknown_sessions": 0,
        }
        method_totals = {
            "timer": {"duration_seconds": 0, "sessions": 0},
            "manual": {"duration_seconds": 0, "sessions": 0},
            "legacy_or_unknown": {"duration_seconds": 0, "sessions": 0},
        }
        topic_rows = []
    else:
        total_seconds = sum(int(row["duration_seconds"]) for row in trusted_study)
        study_summary = {
            "duration_seconds": total_seconds,
            "sessions": len(trusted_study),
            "timer_duration_seconds": method_totals["timer"]["duration_seconds"],
            "timer_sessions": method_totals["timer"]["sessions"],
            "manual_estimate_duration_seconds": method_totals["manual"]["duration_seconds"],
            "manual_estimate_sessions": method_totals["manual"]["sessions"],
            "legacy_or_unknown_duration_seconds": method_totals["legacy_or_unknown"]["duration_seconds"],
            "legacy_or_unknown_sessions": method_totals["legacy_or_unknown"]["sessions"],
        }
    if not study_available:
        overall_state_study = "UNAVAILABLE"
    else:
        overall_state_study = "DATA REVIEW" if study_excluded or unplaceable else (
            "NO DATA" if not trusted_study else "OK"
        )
    schedule_state = "DATA REVIEW" if schedule_issues else "OK"
    overall_state = "DATA REVIEW" if (attendance_state == "DATA REVIEW"
        or overall_state_study == "DATA REVIEW" or schedule_state == "DATA REVIEW") else (
        "NO DATA" if overall["completed"] == 0 and (not study_available or not trusted_study) else "OK"
    )
    trends = _period_aggregates(attendance, study, date_from, date_through, as_of=as_of)
    return {
        "scope": {
            **dict(snapshot.get("scope", {})),
            "semester_name": semester.get("name"),
            "attendance_targets": {"primary": primary_target, "secondary": secondary_target},
            "study_attribution": "semester_calendar_window_only_not_verified_membership",
            "study_subject_or_kind_filter_applied": False,
        },
        "generated_at": snapshot.get("generated_at"),
        "as_of": as_of.isoformat(),
        "semester": semester,
        "attendance": {
            "overall": overall,
            "by_kind": by_kind,
            "subjects": subject_rows,
            "trusted_record_count": overall["completed"],
            "excluded_records": attendance_excluded,
            "state": attendance_state,
            "scope_states": {"overall": attendance_state, "by_kind": category_states, "by_subject": subject_scope_states},
        },
        "study": {
            "available": study_available,
            "unavailable_reason": study_unavailable_reason,
            "summary": study_summary,
            "entry_methods": method_totals,
            "topics": topic_rows,
            "excluded_records": study_excluded,
            "unplaceable_record_ids": [int(item["id"]) for item in unplaceable],
            "state": overall_state_study,
            "attribution": "date-window only; study_sessions has no semester_id or subject_id",
        },
        "schedule_quality": {**schedule_issues, "scope_occurrence_ids": schedule_scope_quality, "generation_coverage": coverage},
        "data_quality": {
            "state": overall_state,
            "generation_coverage": coverage,
            "attendance_excluded_records": attendance_excluded,
            "study_excluded_records": study_excluded,
            "study_unplaceable_records": unplaceable,
            "attendance_excluded_outside_requested_range_ids": sorted(set(attendance_outside_range_ids)),
            "attendance_unplaceable_date_ids": sorted(set(attendance_unplaceable_date_ids)),
            "study_excluded_outside_requested_range_ids": sorted(set(study_outside_range_ids)),
            "study_unplaceable_date_ids": sorted(set(study_unplaceable_date_ids)),
            "schedule": schedule_issues,
            "schedule_scope_occurrence_ids": schedule_scope_quality,
        },
        "trends": trends,
    }
