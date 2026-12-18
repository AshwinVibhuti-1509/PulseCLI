"""Weekly dashboard queries and safe terminal visualizations."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

from rich import box as rich_box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from pulsecli.attendance import (
    AttendanceSummary, attendance_data_quality, attendance_requires_review, attendance_rows,
)
from pulsecli.settings import DEFAULT_PRIMARY_TARGET, DEFAULT_SECONDARY_TARGET, get_attendance_targets
from pulsecli.study import current_streak, daily_study_totals, format_duration, study_data_quality, study_totals_by_topic


@dataclass(frozen=True)
class WeeklyStats:
    start_date: date
    end_date: date
    attendance: list[dict[str, object]]
    daily_seconds: dict[date, int]
    topic_totals: list[sqlite3.Row]
    active_streak: int
    studied_days: int
    longest_streak_in_window: int
    primary_target: int = DEFAULT_PRIMARY_TARGET
    secondary_target: int = DEFAULT_SECONDARY_TARGET
    attendance_quality: dict[str, object] | None = None
    study_quality: dict[str, list[int]] | None = None

    @property
    def total_study_seconds(self) -> int:
        return sum(self.daily_seconds.values())


def _longest_streak(days: set[date], start: date, end: date) -> int:
    best = current = 0
    cursor = start
    while cursor <= end:
        if cursor in days:
            current += 1; best = max(best, current)
        else:
            current = 0
        cursor += timedelta(days=1)
    return best


def build_weekly_stats(connection: sqlite3.Connection, days: int = 7, today: date | None = None) -> WeeklyStats:
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 90:
        raise ValueError('Days must be between 1 and 90.')
    end = today or date.today()
    if not isinstance(end, date):
        raise ValueError('Dashboard date must be a calendar date.')
    if end > date.today():
        raise ValueError('Dashboard date cannot be in the future.')
    start = end - timedelta(days=days - 1)
    daily = daily_study_totals(connection, start, end)
    primary_target, secondary_target = get_attendance_targets(connection)
    return WeeklyStats(
        start_date=start, end_date=end, attendance=attendance_rows(connection),
        daily_seconds=daily, topic_totals=study_totals_by_topic(connection, start, end),
        active_streak=current_streak(connection, end), studied_days=len(daily),
        longest_streak_in_window=_longest_streak(set(daily), start, end),
        primary_target=primary_target, secondary_target=secondary_target,
        attendance_quality=attendance_data_quality(connection),
        study_quality=study_data_quality(connection),
    )


def classify_attendance(summary: AttendanceSummary, primary_target: int = DEFAULT_PRIMARY_TARGET,
                        secondary_target: int = DEFAULT_SECONDARY_TARGET) -> tuple[str, str]:
    """Single authoritative classification using integer cross-products."""
    if not 0 <= secondary_target < primary_target <= 99:
        raise ValueError('Attendance thresholds must satisfy 1 <= secondary < primary <= 99.')
    if attendance_requires_review(summary=summary):
        return 'DATA REVIEW', 'bold yellow'
    if summary.total == 0:
        return 'NO DATA', 'dim'
    attended100 = summary.attended * 100
    if attended100 < secondary_target * summary.total:
        return 'CRITICAL', 'bold red'
    if attended100 < primary_target * summary.total:
        return 'WATCH', 'bold yellow'
    return 'ON TRACK', 'bold green'


def attendance_status(summary: AttendanceSummary, primary_target: int = DEFAULT_PRIMARY_TARGET,
                      secondary_target: int = DEFAULT_SECONDARY_TARGET) -> tuple[str, str]:
    """Compatibility alias for the authoritative attendance classifier."""
    return classify_attendance(summary, primary_target, secondary_target)


def render_dashboard(console: Console, stats: WeeklyStats, *, ascii_output: bool = False) -> None:
    """Render the dashboard without changing its underlying attendance/study data."""
    separator = ' / ' if ascii_output else ' · '
    dash = '-' if ascii_output else '—'
    table_box = rich_box.ASCII if ascii_output else rich_box.ROUNDED
    console.print(Text('PULSECLI  WEEKLY SNAPSHOT', style='bold bright_cyan'))
    date_separator = ' - ' if ascii_output else ' — '
    console.print(Text(f'{stats.start_date:%d %b %Y}{date_separator}{stats.end_date:%d %b %Y}', style='dim'))

    warning_rows: list[tuple[str, str, AttendanceSummary, str]] = []
    tracked_valid_sessions = 0
    if console.width < 100:
        for item in stats.attendance:
            console.print(Text(str(item['name']), style='bold'))
            for group, label in (('class', 'Class'), ('lab', 'Lab'), ('overall', 'Overall')):
                summary = item[group]
                assert isinstance(summary, AttendanceSummary)
                status, style = classify_attendance(summary, stats.primary_target, stats.secondary_target)
                tracked_valid_sessions += summary.total if group == 'overall' else 0
                percentage = f'{summary.percentage:.1f}%' if summary.percentage is not None else dash
                line = Text(f'  {label}: {summary.attended}/{summary.total} | {percentage} | {status}')
                line.append(f' | target {stats.primary_target}%', style='dim')
                console.print(line)
                if status in {'CRITICAL', 'WATCH'}:
                    warning_rows.append((str(item['name']), label, summary, status))
        if not stats.attendance:
            console.print(Text('No attendance subjects yet.', style='dim'))
    else:
        table = Table(title='Attendance health', header_style='bold bright_cyan', border_style='bright_black', box=table_box)
        table.add_column('Subject', no_wrap=False, overflow='fold', max_width=38)
        table.add_column('Type'); table.add_column('A/T', justify='right'); table.add_column('%', justify='right'); table.add_column('Status', justify='center')
        if not stats.attendance:
            table.add_row(dash, dash, dash, dash, dash)
        for item in stats.attendance:
            for group, label in (('class', 'Class'), ('lab', 'Lab'), ('overall', 'Overall')):
                summary = item[group]
                assert isinstance(summary, AttendanceSummary)
                status, style = classify_attendance(summary, stats.primary_target, stats.secondary_target)
                tracked_valid_sessions += summary.total if group == 'overall' else 0
                percentage = f'{summary.percentage:.1f}%' if summary.percentage is not None else dash
                table.add_row(Text(str(item['name'])), Text(label), Text(f'{summary.attended}/{summary.total}'),
                              Text(percentage), Text(status, style=style))
                if status in {'CRITICAL', 'WATCH'}:
                    warning_rows.append((str(item['name']), label, summary, status))
        console.print(table)
    for item in stats.attendance:
        subject_quality = item.get('quality', {})
        if isinstance(subject_quality, dict):
            for key, label in (('class_unresolved', 'Class'), ('lab_unresolved', 'Lab'),
                               ('class_ambiguous_linked', 'Class quarantined-link'),
                               ('lab_ambiguous_linked', 'Lab quarantined-link'),
                               ('class_inconsistent_linked', 'Class inconsistent-link'),
                               ('lab_inconsistent_linked', 'Lab inconsistent-link')):
                ids = subject_quality.get(key, [])
                if ids:
                    console.print(Text(
                        f"{item['name']}{separator}{label} attendance record IDs: " + ', '.join(f'#{rid}' for rid in ids),
                        style='yellow',
                    ))

    if warning_rows:
        console.print(Text('Attendance warnings', style='bold yellow'))
        for subject_name, group_name, summary, classification in warning_rows:
            color = 'red' if classification == 'CRITICAL' else 'yellow'
            filled = max(0, min(20, (summary.attended * 20) // max(1, summary.total)))
            bar = '#' * filled + '-' * (20 - filled)
            percent = summary.percentage or 0.0
            line = Text(f'  {subject_name}{separator}{group_name:<7} ')
            line.append(bar, style=color)
            line.append(f' {percent:5.1f}%  {stats.primary_target}% target', style='dim')
            console.print(line)
    elif tracked_valid_sessions and not attendance_requires_review(quality=stats.attendance_quality):
        console.print(Text(f'Attendance warnings  None {dash} all resolved records meet the {stats.primary_target}% minimum.', style='bold green'))
    elif tracked_valid_sessions:
        console.print(Text('Attendance status  Threshold conclusions suppressed: attendance data requires reconciliation before conclusions.', style='yellow'))
    elif attendance_requires_review(quality=stats.attendance_quality):
        console.print(Text('Attendance status  No trusted totals; attendance data requires reconciliation before conclusions.', style='yellow'))
    else:
        console.print(Text('Attendance status  No valid attendance data to classify.', style='yellow'))

    quality = stats.attendance_quality or {}
    unresolved = len(quality.get('unresolved_legacy_ids', []))
    malformed = len(quality.get('malformed_ids', []))
    future = len(quality.get('future_ids', []))
    out_of_semester = len(quality.get('out_of_semester_ids', []))
    ambiguous_links = len(quality.get('ambiguous_linked_attendance_ids', []))
    inconsistent_links = len(quality.get('inconsistent_linked_attendance_ids', []))
    if attendance_requires_review(quality=quality):
        console.print(Text(
            f'Attendance data review: {unresolved} unresolved legacy session identity record(s), '
            f'{malformed} malformed date record(s), {future} future-dated record(s), '
            f'{out_of_semester} outside recorded-semester boundary record(s), '
            f'{ambiguous_links} quarantined-link record(s), {inconsistent_links} structurally inconsistent link record(s). '
            'These records are excluded from trusted attendance totals until corrected/reconciled.',
            style='yellow'
        ))
        for label, record_key, occurrence_key in (
            ('Quarantined attendance links', 'ambiguous_linked_attendance_ids', 'ambiguous_linked_occurrence_ids'),
            ('Inconsistent attendance links', 'inconsistent_linked_attendance_ids', 'inconsistent_linked_occurrence_ids'),
        ):
            record_ids = quality.get(record_key, [])
            occurrence_ids = quality.get(occurrence_key, [])
            if record_ids:
                console.print(Text(
                    f'{label}: records ' + ', '.join(f'#{rid}' for rid in record_ids)
                    + ('; occurrences ' + ', '.join(f'#{sid}' for sid in occurrence_ids) if occurrence_ids else ''),
                    style='yellow',
                ))
        ambiguous = int(quality.get('ambiguous_legacy_groups', 0))
        unresolved_ids = quality.get('unresolved_legacy_ids', [])
        if unresolved_ids:
            console.print(Text('Unresolved attendance record IDs: ' + ', '.join(f'#{rid}' for rid in unresolved_ids), style='yellow'))
        if ambiguous:
            console.print(Text(f'{ambiguous} legacy date/type group(s) contain multiple unresolved records.', style='yellow'))
        collisions = quality.get('resolved_collision_groups', [])
        if collisions:
            console.print(Text(f'{len(collisions)} date/type group(s) mix unresolved legacy records with resolved sessions.', style='yellow'))

    console.print(Text('Study activity', style='bold bright_cyan'))
    max_seconds = max(stats.daily_seconds.values(), default=0)
    chart_width = 28 if console.width >= 72 else max(8, console.width - 25)
    cursor = stats.start_date
    while cursor <= stats.end_date:
        seconds = stats.daily_seconds.get(cursor, 0)
        filled = (seconds * chart_width // max_seconds) if max_seconds else 0
        line = Text(f'  {cursor:%a %d}  ')
        line.append('#' * filled + '-' * (chart_width - filled), style='green' if seconds else 'bright_black')
        line.append(f'  {seconds / 3600:4.1f}h')
        console.print(line)
        cursor += timedelta(days=1)

    total_days = (stats.end_date - stats.start_date).days + 1
    streak = Text('Study streaks  ')
    streak.append(f'Current: {stats.active_streak} day(s)', style='bright_cyan')
    streak.append('  /  ' if ascii_output else '  ·  ')
    streak.append(f'Best in range: {stats.longest_streak_in_window} day(s)', style='bright_cyan')
    streak.append('  /  ' if ascii_output else '  ·  ')
    streak.append(f'Active days: {stats.studied_days}/{total_days}', style='bright_cyan')
    console.print(streak)
    cadence = ''.join('#' if stats.daily_seconds.get(stats.start_date + timedelta(days=i), 0) > 0 else '-' for i in range(total_days))
    console.print(Text(f'Study-day cadence: {cadence}  (# = at least one valid session)', style='dim'))
    summary_line = Text('Total deep work: ')
    summary_line.append(format_duration(stats.total_study_seconds), style='bold bright_cyan')
    console.print(summary_line)

    study_quality = stats.study_quality or {}
    invalid_study = len(study_quality.get('invalid_ids', []))
    future_study = len(set(study_quality.get('future_ids', [])) | set(study_quality.get('future_timestamp_ids', [])))
    if invalid_study or future_study:
        console.print(Text(f'Study data review: {invalid_study} malformed/inconsistent and {future_study} future-dated record(s) excluded.', style='yellow'))

    if stats.topic_totals:
        topic_table = Table(title='Study breakdown', header_style='bold bright_cyan', border_style='bright_black', box=table_box)
        topic_table.add_column('Topic'); topic_table.add_column('Time', justify='right'); topic_table.add_column('Sessions', justify='right')
        for row in stats.topic_totals:
            topic_table.add_row(Text(str(row['topic'])), str(format_duration(int(row['seconds']))), str(row['sessions']))
        console.print(topic_table)
