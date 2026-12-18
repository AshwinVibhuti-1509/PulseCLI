"""Typer command-line interface for PulseCLI."""

from __future__ import annotations

import os
import re
import sqlite3
import sys
import zipfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterator

import click
import typer
from typer.core import TyperGroup
from typer import rich_utils as typer_rich_utils
from rich import box as rich_box
from rich.console import Console
from rich.table import Table as RichTable
from rich.text import Text

from pulsecli.academics import (
    add_semester,
    find_semester,
    list_semesters,
    set_current_semester,
    subject_name_collisions,
    rename_subject,
    update_subject,
)
from pulsecli.attendance import (
    AttendanceSummary,
    add_subject,
    attendance_history,
    attendance_rows,
    attendance_data_quality,
    attendance_requires_review,
    find_subject,
    calculate_safety,
    delete_attendance,
    edit_attendance,
    list_subjects,
    log_attendance,
    reconcile_attendance_session,
    link_attendance_to_scheduled_session,
    reconcile_attendance_semester,
)
from pulsecli.attendance_trust import assess_attendance_link_trust
from pulsecli.dashboard import build_weekly_stats, classify_attendance, render_dashboard
from pulsecli.database import (
    LATEST_SCHEMA_VERSION,
    PulseDatabaseError,
    backup_database,
    get_connection,
    get_readonly_connection,
    resolve_db_path,
    restore_database,
    schema_status,
    _assert_single_link_database_file,
    _database_operation_lock,
    _validate_schema,
)
from pulsecli.forecast import build_forecast, calculate_scenario
from pulsecli.timetable import (
    add_additional_session, add_holiday, add_rule, cancel_session, disable_rule, enable_rule,
    edit_rule, generate_timetable, get_generation_status, list_holidays,
    list_rules, reschedule_session, scheduled_sessions,
)
from pulsecli.timetable_queries import calendar_sessions, week_sessions
from pulsecli.timetable_validation import parse_date_input
from pulsecli.settings import get_attendance_targets, set_attendance_targets
from pulsecli.analytics import build_analytics, validate_date_range
from pulsecli.analytics_queries import load_analytics_snapshot
from pulsecli.export import (
    build_csv_bundle, serialize_json_export, publish_bytes_atomically,
)
from pulsecli.portable_backup import (
    create_portable_backup, inspect_portable_backup, restore_portable_backup,
)
from pulsecli.study import (
    delete_study_session,
    edit_study_session,
    format_duration,
    log_manual_session,
    run_pomodoro,
    study_data_quality,
    study_history,
    study_totals_by_topic,
)

console = Console()
ASCII_MODE = False


def _cli_argv_has(option: str) -> bool:
    """Inspect process arguments for eager help rendering, before callbacks run."""
    return option in sys.argv[1:]


def _disable_rich_help(command: click.Command) -> None:
    """Use Click's plain ASCII formatter for help when --ascii was requested."""
    if hasattr(command, "rich_markup_mode"):
        command.rich_markup_mode = None
    if isinstance(command, TyperGroup):
        for child in command.commands.values():
            _disable_rich_help(child)


class PulseTyperGroup(TyperGroup):
    """Root group that propagates terminal preferences into Click contexts."""

    def main(self, *args: object, **kwargs: object) -> object:
        # Typer's ``_main`` renders parser exceptions through Rich before the
        # root callback can run. Select Click's plain formatter for --ascii
        # during the entire parse/invoke lifecycle, including usage errors.
        command_args = kwargs.get("args")
        if command_args is None:
            command_args = sys.argv[1:]
        ascii_mode = "--ascii" in command_args
        if not ascii_mode:
            return super().main(*args, **kwargs)
        original_markup_mode = self.rich_markup_mode
        self.rich_markup_mode = None
        try:
            return super().main(*args, **kwargs)
        finally:
            self.rich_markup_mode = original_markup_mode

    def make_context(self, info_name: str | None, args: list[str], parent: click.Context | None = None, **extra: object) -> click.Context:
        if parent is None and (bool(os.environ.get("NO_COLOR")) or "--no-color" in args):
            # Click inherits this color decision into child contexts, including
            # eager help and UsageError rendering (which run before callbacks).
            extra["color"] = False
        return super().make_context(info_name, args, parent=parent, **extra)

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        command = super().get_command(ctx, cmd_name)
        if command is not None and _cli_argv_has("--ascii"):
            _disable_rich_help(command)
        return command

    def format_help(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        if _cli_argv_has("--ascii"):
            _disable_rich_help(self)
        return super().format_help(ctx, formatter)


# Typer renders eager help through its own Rich Console, not the application's
# Console. Adapt that dedicated renderer for the two global terminal controls.
# This uses Typer's rich_utils rendering hook, so application output and help
# share the same environment/argument contract without editing rendered text.
_original_typer_help_console = typer_rich_utils._get_rich_console


def _pulse_typer_help_console(stderr: bool = False) -> Console:
    help_console = _original_typer_help_console(stderr=stderr)
    if bool(os.environ.get("NO_COLOR")) or _cli_argv_has("--no-color"):
        help_console.no_color = True
        help_console._color_system = None
    return help_console


typer_rich_utils._get_rich_console = _pulse_typer_help_console


def Table(*args: object, **kwargs: object) -> RichTable:
    """Create a Rich table using ASCII borders when requested by the root CLI."""
    if ASCII_MODE and "box" not in kwargs:
        kwargs["box"] = rich_box.ASCII
    return RichTable(*args, **kwargs)


def _ui_dash() -> str:
    return "-" if ASCII_MODE else "—"


def _ui_separator() -> str:
    return " / " if ASCII_MODE else " · "


def _ui_arrow() -> str:
    return " -> " if ASCII_MODE else " → "


def _ui_time_range(start: object, end: object) -> str:
    separator = "-" if ASCII_MODE else "–"
    return f"{start}{separator}{end}"


app = typer.Typer(
    cls=PulseTyperGroup,
    name="pulse",
    help="PulseCLI - your offline academic command center.",
    epilog=(
        "First run: pulse --db ./college-records.db init, then add a semester and subjects.\n"
        "Daily: pulse today | pulse attendance log SUBJECT attended | pulse study log TOPIC MINUTES.\n"
        "Read-only: pulse today, pulse attendance report, pulse forecast, pulse analytics semester.\n"
        "Use --db PATH before a command, or set PULSECLI_DB. See docs/CLI-GUIDE.md for full workflows."
    ),
    no_args_is_help=True,
    rich_markup_mode="rich",
)
subject_app = typer.Typer(help="Create and organize attendance subjects.", no_args_is_help=True)
semester_app = typer.Typer(help="Organize subjects into academic semesters.", no_args_is_help=True)
attendance_app = typer.Typer(help="Log, correct, delete, and review attendance records.", no_args_is_help=True)
study_app = typer.Typer(help="Run focus timers and track study time.", no_args_is_help=True)
config_app = typer.Typer(help="View and configure attendance policy thresholds.", no_args_is_help=True)
db_app = typer.Typer(help="Inspect and migrate the local SQLite database.", no_args_is_help=True)
timetable_app = typer.Typer(help="Create and review recurring class/lab schedules.", no_args_is_help=True)
timetable_rule_app = typer.Typer(help="Manage recurring timetable rules.", no_args_is_help=True)
timetable_holiday_app = typer.Typer(help="Manage full-day semester holidays.", no_args_is_help=True)
timetable_session_app = typer.Typer(help="Manage materialized schedule occurrences.", no_args_is_help=True)
forecast_app = typer.Typer(help="Read-only semester-end attendance planning.", invoke_without_command=True, no_args_is_help=False)
analytics_app = typer.Typer(help="Read-only semester attendance and study analytics.", no_args_is_help=True)
export_app = typer.Typer(help="Export trusted analytics and preserved source records.", no_args_is_help=True)
portable_backup_app = typer.Typer(help="Create, inspect, preview and apply portable backups.", no_args_is_help=True)
timetable_app.add_typer(timetable_rule_app, name="rule")
timetable_app.add_typer(timetable_holiday_app, name="holiday")
timetable_app.add_typer(timetable_session_app, name="session")
app.add_typer(subject_app, name="subject", rich_help_panel="Academic setup")
app.add_typer(semester_app, name="semester", rich_help_panel="Academic setup")
app.add_typer(config_app, name="config", rich_help_panel="Academic setup")
app.add_typer(attendance_app, name="attendance", rich_help_panel="Daily activity")
app.add_typer(study_app, name="study", rich_help_panel="Study tracking")
app.add_typer(timetable_app, name="timetable", rich_help_panel="Attendance planning and timetable")
app.add_typer(forecast_app, name="forecast", rich_help_panel="Attendance planning and timetable")
app.add_typer(analytics_app, name="analytics", rich_help_panel="Analytics and export")
app.add_typer(export_app, name="export", rich_help_panel="Analytics and export")
app.add_typer(db_app, name="db", rich_help_panel="Recovery and maintenance")
app.add_typer(portable_backup_app, name="portable-backup", rich_help_panel="Recovery and maintenance")


@app.callback()
def main(
    ctx: typer.Context,
    db: Path | None = typer.Option(
        None,
        "--db",
        help="SQLite database path. Defaults to ~/.pulsecli/pulse.db (or PULSECLI_DB).",
        show_default=False,
    ),
    no_color: bool = typer.Option(
        False, "--no-color", help="Disable terminal color (also respects the NO_COLOR environment variable)."
    ),
    ascii_output: bool = typer.Option(
        False, "--ascii", help="Use ASCII table borders and application-generated separators."
    ),
) -> None:
    """Initialize the shared application context and terminal preferences."""
    global ASCII_MODE
    ctx.ensure_object(dict)
    ctx.obj["db_path"] = resolve_db_path(db)
    ASCII_MODE = ascii_output
    # Standard NO_COLOR behavior: any non-empty value disables styling.
    disable_color = bool(no_color or os.environ.get("NO_COLOR"))
    console.no_color = disable_color
    # Rich selects its color system when the Console is constructed; changing
    # ``no_color`` later does not clear that selection. Reset it per invocation.
    console._color_system = None if disable_color else console._detect_color_system()


def _db_path(ctx: typer.Context) -> Path:
    return Path(ctx.obj["db_path"])


def _print_error(message: str) -> None:
    output = Text("Error: ", style="bold red")
    output.append(str(message))
    console.print(output)


@contextmanager
def _connection(ctx: typer.Context) -> Iterator[sqlite3.Connection]:
    """Open a migrated database and turn operational failures into CLI errors."""
    try:
        with get_connection(_db_path(ctx)) as connection:
            yield connection
    except PulseDatabaseError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=2) from exc
    except OSError as exc:
        _print_error(f"File-system operation failed: {exc}")
        raise typer.Exit(code=2) from exc


@contextmanager
def _readonly_connection(ctx: typer.Context) -> Iterator[sqlite3.Connection]:
    """Open an existing current-schema database without initialization or migration."""
    try:
        with get_readonly_connection(_db_path(ctx)) as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version != LATEST_SCHEMA_VERSION:
                raise PulseDatabaseError(
                    f"Read-only analytics, exports and forecasts require schema version {LATEST_SCHEMA_VERSION}; this database is version {version}. "
                    "Run 'pulse init' (or 'pulse db migrate') explicitly, then retry. These commands do not initialize or migrate databases."
                )
            yield connection
    except PulseDatabaseError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=2) from exc
    except OSError as exc:
        _print_error(f"File-system operation failed: {exc}")
        raise typer.Exit(code=2) from exc



@contextmanager
def _today_readonly_connection(ctx: typer.Context) -> Iterator[tuple[sqlite3.Connection, str | None]]:
    """Open today's read-only view, including a narrow link-diagnostic fallback.

    A rejected attendance link can be the first of several domain errors.
    The fallback checks structure and integrity only. Its rows may be used
    to identify suspect links, never to compute a daily report.
    """
    path = _db_path(ctx).expanduser().resolve()
    entered = False
    validation_error: PulseDatabaseError | None = None
    try:
        with get_readonly_connection(path) as connection:
            entered = True
            yield connection, None
        return
    except PulseDatabaseError as exc:
        if entered:
            raise
        if re.fullmatch(
            r"Attendance record #\d+ is inconsistent with its linked scheduled occurrence\.",
            str(exc),
        ) is None:
            _print_error(str(exc))
            raise typer.Exit(code=2) from exc
        validation_error = exc

    connection: sqlite3.Connection | None = None
    try:
        with _database_operation_lock(path):
            _assert_single_link_database_file(path)
            uri = path.as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=5.0)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version != LATEST_SCHEMA_VERSION:
                raise PulseDatabaseError(
                    f"Diagnostic attendance review requires schema version {LATEST_SCHEMA_VERSION}; found {version}."
                )
            # Full domain validation has failed. No schedule is certified here.
            _validate_schema(connection, version)
            integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
            if integrity.casefold() != "ok":
                raise PulseDatabaseError(f"SQLite integrity check failed: {integrity}.")
            _assert_single_link_database_file(path)
            yield connection, str(validation_error)
    except PulseDatabaseError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=2) from exc
    except (OSError, sqlite3.Error) as exc:
        _print_error(f"Cannot inspect database read-only: {exc}")
        raise typer.Exit(code=2) from exc
    finally:
        if connection is not None:
            connection.close()

def _percentage(summary: AttendanceSummary) -> str:
    return f"{summary.percentage:.2f}%" if summary.percentage is not None else _ui_dash()


def _compact_card(title: str, fields: list[tuple[str, object]], *, title_style: str = "bold bright_cyan") -> None:
    """Render labeled, wrapping fields instead of a lossy narrow table."""
    console.print(Text(title, style=title_style))
    for label, value in fields:
        line = Text(f"  {label}: ")
        if isinstance(value, Text):
            line.append(value)
        else:
            line.append(str(value))
        console.print(line)


def _safety_label(attended: int, total: int, target: int) -> str:
    result = calculate_safety(attended, total, target)
    if result.no_data:
        return "No data"
    if result.skips_available is not None:
        return f"Skip {result.skips_available}"
    return f"Attend {result.consecutive_attends_needed}"


def _resolve_semester_id(connection: sqlite3.Connection, semester_name: str | None) -> int:
    if semester_name:
        return int(find_semester(connection, semester_name)["id"])
    row = connection.execute("SELECT id,name FROM semesters WHERE is_current=1").fetchone()
    if row is None:
        raise ValueError("No current semester is selected. Supply --semester or use 'pulse semester set-current'.")
    return int(row["id"])


def _render_forecast_result(result: object, label: str) -> None:
    math = result.math
    state = "READY" if result.definitive else "DATA REVIEW"
    if console.width < 100:
        _compact_card(
            f"{label}{_ui_separator()}{state}",
            [("Trusted attended / completed", f"{result.attended}/{result.completed}"),
             ("Future eligible sessions", result.remaining),
             ("Required future attends", "No data" if math.no_data else math.required_future_attended),
             ("Maximum absence buffer", _ui_dash() if math.no_data or not math.reachable else math.maximum_absence_buffer),
             ("Maximum possible attendance", "No data" if math.no_data else f"{math.maximum_possible_attended}/{math.maximum_possible_total}")],
        )
    else:
        table = Table(title=Text(f"{label}{_ui_separator()}{state}"), header_style="bold bright_cyan", border_style="bright_black")
        table.add_column("Trusted A/T", justify="right")
        table.add_column("Future eligible", justify="right")
        table.add_column("Required attend", justify="right")
        table.add_column("Max absence", justify="right")
        table.add_column("Maximum possible", justify="right")
        table.add_row(
            f"{result.attended}/{result.completed}", str(result.remaining),
            "No data" if math.no_data else str(math.required_future_attended),
            _ui_dash() if math.no_data or not math.reachable else str(math.maximum_absence_buffer),
            "No data" if math.no_data else f"{math.maximum_possible_attended}/{math.maximum_possible_total}",
        )
        console.print(table)
    if result.current_recovery_attends is not None:
        console.print(Text(
            f"Current recovery: {result.current_recovery_attends} consecutive attended session(s) to reach {math.target}% from the trusted historical baseline.",
            style="dim",
        ))
    if not result.definitive:
        for reason in result.review_reasons:
            console.print(Text(f"Forecast suppressed: {reason}.", style="yellow"))
        for key, ids in result.review_ids.items():
            if ids:
                console.print(Text(f"{key.replace('_', ' ')}: " + ", ".join(f"#{item}" for item in sorted(set(ids))), style="yellow"))
    elif math.no_data:
        console.print(Text("No completed or remaining scheduled sessions are available for this scope.", style="dim"))
    elif not math.reachable:
        console.print(Text(
            f"This mathematical planning target is unreachable: {math.required_future_attended} future attends would be required, but only {math.remaining} eligible sessions remain. No ordinary absence allowance applies.",
            style="yellow",
        ))
    else:
        console.print(Text(
            f"Maximum mathematical absence buffer: {math.maximum_absence_buffer}. The {math.target}% target is a hypothetical planning assumption, not official college policy.",
            style="green",
        ))


@app.command("init", rich_help_panel="Academic setup")
def initialize(ctx: typer.Context) -> None:
    """Create or migrate the local database and show its location."""
    path = _db_path(ctx)
    with _connection(ctx):
        pass
    console.print(Text("PulseCLI is ready.", style="bold green"))
    console.print(Text(f"Database: {path}", style="cyan"))
    console.print(Text(f"Schema version: {LATEST_SCHEMA_VERSION}", style="cyan"))


def _print_link_diagnostics(connection: sqlite3.Connection, error: str) -> None:
    """Report suspect links across the database, including outside the requested day."""
    console.print(Text("READ-ONLY DATA REVIEW - UNVALIDATED - DIAGNOSTIC ONLY", style="bold yellow"))
    console.print(Text(error))
    console.print(Text(
        "Normal validation has not succeeded. Further domain errors may exist. "
        "The daily report is unavailable. Rejected links are untrusted.",
        style="yellow",
    ))
    rows = connection.execute(
        """SELECT a.id,a.scheduled_session_id,a.subject_id,a.semester_id,a.kind,
                  a.occurred_on,a.session_number,s.status AS occurrence_status
           FROM attendance a LEFT JOIN scheduled_sessions s ON s.id=a.scheduled_session_id
           WHERE a.scheduled_session_id IS NOT NULL ORDER BY a.id"""
    )
    for row in rows:
        if assess_attendance_link_trust(connection, row).inconsistent:
            status = " (CANCELLED)" if row["occurrence_status"] == "cancelled" else ""
            console.print(Text(
                f"Linked attendance record IDs requiring review: #{row['id']} "
                f"-> occurrence #{row['scheduled_session_id']}{status}"
            ))


@app.command("today", rich_help_panel="Daily activity")
def today_command(
    ctx: typer.Context,
    semester: str | None = typer.Option(None, "--semester", help="Semester name; defaults to the current semester."),
    date_value: str | None = typer.Option(None, "--date", help="Date to review in YYYY-MM-DD format; defaults to today."),
) -> None:
    """Show the selected date's scheduled sessions and explicit attendance (read-only)."""
    try:
        selected_date = parse_date_input(date_value, "Today date") if date_value else date.today()
        with _today_readonly_connection(ctx) as (connection, validation_warning):
            if validation_warning:
                _print_link_diagnostics(connection, validation_warning)
                return
            semester_id = _resolve_semester_id(connection, semester)
            selected_semester = connection.execute(
                "SELECT id,name,starts_on,ends_on FROM semesters WHERE id=?", (semester_id,)
            ).fetchone()
            if selected_semester is None:
                raise ValueError("The selected semester no longer exists. Run 'pulse semester list' and retry.")

            occurrences = scheduled_sessions(
                connection, semester_id=semester_id,
                starts_on=selected_date, ends_on=selected_date,
            )
            occurrence_ids = [int(row["id"]) for row in occurrences]
            placeholders = ",".join("?" for _ in occurrence_ids) or "NULL"
            date_records = connection.execute(
                f"""SELECT a.id,a.subject_id,s.name AS subject_name,a.kind,a.status,a.occurred_on,
                           a.session_number,a.semester_id,a.scheduled_session_id
                    FROM attendance a JOIN subjects s ON s.id=a.subject_id
                    WHERE a.scheduled_session_id IN ({placeholders})
                       OR (a.occurred_on=? AND (
                           a.semester_id=? OR (a.semester_id IS NULL AND s.semester_id=?)
                       ))
                    ORDER BY a.id""",
                (*occurrence_ids, selected_date.isoformat(), semester_id, semester_id),
            ).fetchall()

            attendance_by_occurrence: dict[int, list[sqlite3.Row]] = {}
            unlinked_records: list[sqlite3.Row] = []
            unknown_semester_records: list[sqlite3.Row] = []
            unrepresented_linked: list[sqlite3.Row] = []
            selected_id_set = set(occurrence_ids)
            for record in date_records:
                linked_id = record["scheduled_session_id"]
                if linked_id is not None:
                    if int(linked_id) in selected_id_set:
                        attendance_by_occurrence.setdefault(int(linked_id), []).append(record)
                    else:
                        unrepresented_linked.append(record)
                elif record["semester_id"] is None:
                    unknown_semester_records.append(record)
                else:
                    unlinked_records.append(record)

            semester_start = selected_semester["starts_on"]
            semester_end = selected_semester["ends_on"]
            in_semester_window = not (
                (semester_start and selected_date.isoformat() < str(semester_start))
                or (semester_end and selected_date.isoformat() > str(semester_end))
            )
            coverage_ok, coverage_reason = get_generation_status(connection, semester_id)

            rendered: list[tuple[sqlite3.Row, str, str]] = []
            trusted_attended = 0
            trusted_skipped = 0
            unresolved_ids: list[int] = []
            ambiguous_ids: list[int] = []
            inconsistent_ids: list[int] = []
            linked_review_ids: list[int] = []
            review_occurrence_ids: list[int] = []

            def collect_link_review(record: sqlite3.Row, trust: object) -> None:
                record_id = int(record["id"])
                if record["session_number"] is None:
                    unresolved_ids.append(record_id)
                if trust.ambiguous:
                    ambiguous_ids.append(record_id)
                if trust.inconsistent:
                    inconsistent_ids.append(record_id)
                if trust.ambiguous or trust.inconsistent or record["session_number"] is None:
                    linked_review_ids.append(record_id)
                    if trust.occurrence_id is not None:
                        review_occurrence_ids.append(int(trust.occurrence_id))

            def inspect_linked(records: list[sqlite3.Row]) -> list[tuple[sqlite3.Row, object]]:
                results: list[tuple[sqlite3.Row, object]] = []
                for item in records:
                    trust = assess_attendance_link_trust(connection, item)
                    collect_link_review(item, trust)
                    results.append((item, trust))
                return results

            for occurrence in occurrences:
                occurrence_id = int(occurrence["id"])
                linked = attendance_by_occurrence.pop(occurrence_id, [])
                assessed = inspect_linked(linked)
                note = str(occurrence["cancellation_reason"] or "") if occurrence["status"] == "cancelled" else ""

                if occurrence["status"] == "cancelled":
                    outcome = "CANCELLED"
                    if assessed:
                        ids = ", ".join(f"#{int(item['id'])}" for item, _ in assessed)
                        outcome += f" - linked attendance requires review ({ids})"
                        note = (note + "; " if note else "") + "Cancelled occurrences cannot support trusted linked attendance."
                elif bool(occurrence["identity_conflict"]):
                    outcome = "AMBIGUOUS - pending review"
                    if assessed:
                        ids = ", ".join(f"#{int(item['id'])}" for item, _ in assessed)
                        outcome += f" (attendance {ids})"
                    note = "Schedule identity is marked ambiguous; linked attendance is excluded from trusted totals."
                elif not assessed:
                    outcome = "PENDING"
                    note = "No linked attendance record; this is not treated as skipped."
                elif len(assessed) > 1:
                    ids = ", ".join(f"#{int(item['id'])}" for item, _ in assessed)
                    outcome = f"REVIEW - multiple links ({ids})"
                    note = "Multiple attendance records refer to this occurrence."
                    ambiguous_ids.extend(int(item["id"]) for item, _ in assessed)
                    linked_review_ids.extend(int(item["id"]) for item, _ in assessed)
                    review_occurrence_ids.append(occurrence_id)
                else:
                    record, trust = assessed[0]
                    record_id = int(record["id"])
                    if trust.trusted and record["session_number"] is not None and in_semester_window and selected_date <= date.today():
                        outcome = f"{str(record['status']).upper()} (attendance #{record_id})"
                        if record["status"] == "attended":
                            trusted_attended += 1
                        elif record["status"] == "skipped":
                            trusted_skipped += 1
                    else:
                        outcome = f"REVIEW - attendance #{record_id} is untrusted"
                        if trust.ambiguous:
                            note = "Linked attendance is ambiguous and excluded from trusted totals."
                        elif trust.inconsistent:
                            note = "Linked attendance does not match an active occurrence and is excluded from trusted totals."
                        elif record["session_number"] is None:
                            note = "Attendance has no resolved session identity; reconcile it explicitly."
                        elif not in_semester_window:
                            note = "The selected date is outside the recorded semester window."
                        else:
                            note = "Future-dated attendance is not included in trusted totals."
                rendered.append((occurrence, outcome, note))

            # Linked rows whose occurrence is not part of this selected day's
            # materialized timetable are still relevant when their attendance
            # snapshot is dated today; report both sides without reassigning it.
            inspect_linked(unrepresented_linked)

            for record in unlinked_records:
                record_id = int(record["id"])
                if record["session_number"] is None:
                    unresolved_ids.append(record_id)
                if record["session_number"] is not None and in_semester_window and selected_date <= date.today():
                    if record["status"] == "attended":
                        trusted_attended += 1
                    elif record["status"] == "skipped":
                        trusted_skipped += 1

            for record in unknown_semester_records:
                if record["session_number"] is None:
                    unresolved_ids.append(int(record["id"]))

        console.print(Text(
            f"Pulse today - {selected_date.isoformat()} - {selected_semester['name']}",
            style="bold cyan",
        ))
        if selected_date < date.today():
            console.print(Text("Past date: showing currently stored outcomes, not an as-of forecast.", style="dim"))
        elif selected_date > date.today():
            console.print(Text("Future date: showing planned timetable only; future attendance is not included in trusted totals.", style="dim"))
        else:
            console.print(Text("Current date: showing recorded outcomes and planned sessions.", style="dim"))

        if not in_semester_window:
            console.print(Text("The selected date is outside this semester's recorded date window.", style="yellow"))
        if coverage_ok:
            console.print(Text("Timetable coverage: COMPLETE for the selected semester.", style="green"))
        else:
            console.print(Text(f"Timetable coverage: INCOMPLETE / UNVERIFIED. {coverage_reason}", style="yellow"))

        if console.width < 100:
            if not rendered:
                if coverage_ok:
                    console.print(Text("No scheduled occurrences for this date; timetable coverage is verified.", style="dim"))
                else:
                    console.print(Text("No scheduled occurrences are materialized for this date; the timetable may be ungenerated or incomplete.", style="yellow"))
            for occurrence, outcome, note in rendered:
                console.print(Text(
                    f"Occurrence #{occurrence['id']} | {_ui_time_range(occurrence['starts_at'], occurrence['ends_at'])} | {selected_date.isoformat()}",
                    style="bold",
                ))
                console.print(Text(f"Subject: {occurrence['subject_name']} | Kind: {occurrence['kind']}"))
                console.print(Text(f"Outcome: {outcome}"))
                console.print(Text(f"Room: {occurrence['room'] or _ui_dash()}"))
                if note:
                    console.print(Text(f"Reason: {note}", style="yellow" if outcome.startswith(("REVIEW", "AMBIGUOUS")) or occurrence["status"] == "cancelled" else "dim"))
        else:
            table = Table(title="Scheduled occurrences", header_style="bold bright_cyan", border_style="bright_black")
            table.add_column("ID", justify="right")
            table.add_column("Time")
            table.add_column("Subject", overflow="fold")
            table.add_column("Kind")
            table.add_column("Outcome", overflow="fold")
            table.add_column("Room", overflow="fold")
            for occurrence, outcome, note in rendered:
                table.add_row(
                    str(occurrence["id"]), _ui_time_range(occurrence["starts_at"], occurrence["ends_at"]),
                    Text(str(occurrence["subject_name"])), str(occurrence["kind"]), outcome,
                    Text(str(occurrence["room"] or _ui_dash())),
                )
            if not rendered:
                table.add_row(_ui_dash(), _ui_dash(), "No scheduled occurrences", _ui_dash(), _ui_dash(), _ui_dash())
            console.print(table)
            for occurrence, outcome, note in rendered:
                if note:
                    console.print(Text(f"Occurrence #{occurrence['id']}: {note}", style="yellow"))

        console.print(Text(
            f"Trusted attendance for this date: {trusted_attended} attended / "
            f"{trusted_skipped} skipped ({trusted_attended + trusted_skipped} total).",
            style="bold",
        ))
        if unlinked_records:
            console.print(Text("Unlinked attendance records (not assigned to a timetable occurrence; origin not independently verified):", style="yellow"))
            for record in unlinked_records:
                identity = "UNRESOLVED" if record["session_number"] is None else "unlinked record"
                console.print(Text(
                    f"Attendance #{record['id']} | {record['subject_name']} | {record['kind']} | "
                    f"{str(record['status']).upper()} | {identity}", style="yellow",
                ))
        if unknown_semester_records:
            console.print(Text("Attendance with unknown semester membership (not assigned to this semester and not counted):", style="yellow"))
            for record in unknown_semester_records:
                console.print(Text(
                    f"Attendance #{record['id']} | {record['subject_name']} | {record['kind']} | "
                    f"{str(record['status']).upper()} | semester membership unknown",
                    style="yellow",
                ))
        if unrepresented_linked:
            console.print(Text("Linked attendance not represented by a selected-date scheduled occurrence:", style="yellow"))
            for record in unrepresented_linked:
                console.print(Text(
                    f"Attendance #{record['id']} | occurrence #{record['scheduled_session_id']} | "
                    f"{record['subject_name']} | review link/occurrence identity", style="yellow",
                ))
        if unresolved_ids or ambiguous_ids or inconsistent_ids:
            console.print(Text(
                "Data review: "
                f"unresolved attendance IDs {', '.join('#'+str(x) for x in sorted(set(unresolved_ids))) or 'none'}; "
                f"ambiguous attendance IDs {', '.join('#'+str(x) for x in sorted(set(ambiguous_ids))) or 'none'}; "
                f"inconsistent attendance IDs {', '.join('#'+str(x) for x in sorted(set(inconsistent_ids))) or 'none'}.",
                style="yellow",
            ))
            if linked_review_ids:
                console.print(Text(
                    "Linked attendance record IDs requiring review: " + ", ".join(f"#{x}" for x in sorted(set(linked_review_ids))),
                    style="yellow",
                ))
            if review_occurrence_ids:
                console.print(Text(
                    "Scheduled occurrence IDs requiring review: " + ", ".join(f"#{x}" for x in sorted(set(review_occurrence_ids))),
                    style="yellow",
                ))
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


# ---------------------------------------------------------------------------
# Academic organization
# ---------------------------------------------------------------------------


@semester_app.command("add")
def semester_add(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Semester name, e.g. Semester 3."),
    start_date: str | None = typer.Option(None, "--start-date", help="Start date (YYYY-MM-DD)."),
    end_date: str | None = typer.Option(None, "--end-date", help="End date (YYYY-MM-DD)."),
    current: bool = typer.Option(False, "--current", help="Make this the current semester."),
) -> None:
    """Create an academic semester, optionally with a date range."""
    try:
        starts = date.fromisoformat(start_date) if start_date else None
        ends = date.fromisoformat(end_date) if end_date else None
        with _connection(ctx) as connection:
            semester_id = add_semester(connection, name, starts, ends, current)
        output = Text("Added semester: ", style="green")
        output.append(name.strip())
        output.append(f" (ID {semester_id})", style="dim")
        console.print(output)
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@semester_app.command("list")
def semester_list(ctx: typer.Context) -> None:
    """List academic semesters and the currently selected semester."""
    with _connection(ctx) as connection:
        rows = list_semesters(connection)
    table = Table(title="Academic semesters", header_style="bold bright_cyan", border_style="bright_black")
    table.add_column("ID", justify="right", style="dim")
    table.add_column("Semester", style="bold")
    table.add_column("Start")
    table.add_column("End")
    table.add_column("Current", justify="center")
    if not rows:
        table.add_row(_ui_dash(), "No semesters created", _ui_dash(), _ui_dash(), _ui_dash())
    for row in rows:
        table.add_row(
            str(row["id"]), Text(str(row["name"])), str(row["starts_on"] or _ui_dash()),
            str(row["ends_on"] or _ui_dash()), "YES" if row["is_current"] else "",
        )
    console.print(table)


@semester_app.command("set-current")
def semester_set_current(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Existing semester name."),
) -> None:
    """Mark one existing semester as current."""
    try:
        with _connection(ctx) as connection:
            set_current_semester(connection, name)
        output = Text("Current semester set to: ", style="green")
        output.append(name.strip())
        console.print(output)
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@subject_app.command("add")
def subject_add(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Subject name, e.g. Mathematics."),
    code: str | None = typer.Option(None, "--code", help="Unique subject code, e.g. 24MAT101."),
    semester: str | None = typer.Option(None, "--semester", help="Existing semester name."),
) -> None:
    """Add a subject with an optional subject code and semester."""
    try:
        with _connection(ctx) as connection:
            subject_id = add_subject(connection, name, code=code, semester_name=semester)
        suffix = f"{_ui_separator()}{code.strip().upper()}" if code else ""
        if semester:
            suffix += f"{_ui_separator()}{semester.strip()}"
        output = Text("Added subject: ", style="green")
        output.append(name.strip(), style="bold")
        output.append(suffix)
        output.append(f" (ID {subject_id})", style="dim")
        console.print(output)
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@subject_app.command("list")
def subject_list(ctx: typer.Context) -> None:
    """List all attendance subjects, codes, and semester assignments."""
    with _connection(ctx) as connection:
        subjects = list_subjects(connection)
    table = Table(title="Your subjects", header_style="bold bright_cyan", border_style="bright_black")
    table.add_column("ID", justify="right", style="dim")
    table.add_column("Code")
    table.add_column("Subject", style="bold")
    table.add_column("Semester")
    if not subjects:
        table.add_row(_ui_dash(), _ui_dash(), "No subjects yet. Add one with: pulse subject add \"Mathematics\"", _ui_dash())
    else:
        for subject in subjects:
            table.add_row(
                str(subject["id"]), Text(str(subject["code"] or _ui_dash())),
                Text(str(subject["name"])), Text(str(subject["semester"] or "Unassigned")),
            )
    console.print(table)


@subject_app.command("update")
def subject_update(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Existing subject name."),
    code: str | None = typer.Option(None, "--code", help="Set or replace subject code."),
    semester: str | None = typer.Option(None, "--semester", help="Assign an existing semester."),
    unassign_semester: bool = typer.Option(False, "--unassign-semester", help="Remove semester assignment."),
) -> None:
    """Update a subject code or semester assignment."""
    try:
        with _connection(ctx) as connection:
            update_subject(connection, name, code=code, semester_name=semester, unassign_semester=unassign_semester)
        output = Text("Updated subject: ", style="green")
        output.append(name.strip())
        console.print(output)
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@subject_app.command("rename")
def subject_rename(ctx: typer.Context, subject_id: int = typer.Argument(..., min=1),
                   new_name: str = typer.Argument(...)) -> None:
    """Rename by stable subject ID; attendance foreign keys remain unchanged."""
    try:
        with _connection(ctx) as connection:
            row = connection.execute("SELECT name FROM subjects WHERE id=?", (subject_id,)).fetchone()
            if row is None:
                raise ValueError(f"Subject ID {subject_id} was not found.")
            old_name = str(row["name"])
            rename_subject(connection, subject_id, new_name)
        output = Text("Renamed subject: ", style="green")
        output.append(old_name)
        output.append(_ui_arrow())
        output.append(new_name.strip(), style="bold")
        output.append(f" (ID {subject_id})", style="dim")
        console.print(output)
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@subject_app.command("collisions")
def subject_collisions(ctx: typer.Context) -> None:
    """List historical subject names colliding under Unicode casefold matching."""
    with _connection(ctx) as connection:
        rows = subject_name_collisions(connection)
    table = Table(title="Unicode subject-name collisions", header_style="bold bright_cyan")
    table.add_column("IDs"); table.add_column("Names")
    if not rows:
        table.add_row(_ui_dash(), "No normalization collisions")
    for row in rows:
        table.add_row(Text(str(row["ids"])), Text(str(row["names"])))
    console.print(table)


# ---------------------------------------------------------------------------
# Attendance records
# ---------------------------------------------------------------------------


@attendance_app.command("log")
def attendance_log(
    ctx: typer.Context,
    subject: str = typer.Argument(..., help="An existing subject."),
    status: str = typer.Argument(..., help="Use 'attended' or 'skipped'."),
    kind: str = typer.Option("class", "--kind", help="Session type: class or lab."),
    date_value: str | None = typer.Option(None, "--date", help="Session date in YYYY-MM-DD format."),
    note: str = typer.Option("", "--note", help="Optional note for this session."),
    session: int = typer.Option(1, "--session", min=1, help="Positive daily session number (default: 1)."),
    scheduled_session: int | None = typer.Option(None, "--scheduled-session", min=1, help="Explicit planned occurrence ID to complete and link."),
) -> None:
    """Log one attended or skipped class/lab session and print its stable ID."""
    try:
        session_date = parse_date_input(date_value, "Attendance date") if date_value else (None if scheduled_session is not None else date.today())
        normalized_status = status.strip().casefold()
        normalized_kind = kind.strip().casefold()
        with _connection(ctx) as connection:
            record_id = log_attendance(
                connection, subject, normalized_status, normalized_kind, session_date, note, session,
                scheduled_session_id=scheduled_session,
            )
            if session_date is None and scheduled_session is not None:
                linked_row = connection.execute(
                    "SELECT scheduled_on FROM scheduled_sessions WHERE id=?", (scheduled_session,)
                ).fetchone()
                session_date = date.fromisoformat(str(linked_row["scheduled_on"]))
        verb = "Attended" if normalized_status == "attended" else "Skipped"
        output = Text("Logged: ", style="green")
        output.append(verb)
        output.append(f"{_ui_separator()}{subject.strip()}{_ui_separator()}{normalized_kind}{_ui_separator()}{session_date.isoformat()}")
        console.print(output)
        suffix = f"record ID {record_id}{_ui_separator()}session {session}"
        if scheduled_session is not None:
            suffix += f"{_ui_separator()}linked occurrence #{scheduled_session}"
        console.print(Text(suffix, style="bold cyan"))
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@attendance_app.command("report")
def attendance_report(
    ctx: typer.Context,
    subject: str | None = typer.Argument(None, help="Optional subject name; omit for all subjects."),
) -> None:
    """Show attendance percentages and exact safety buffers at configured targets."""
    with _connection(ctx) as connection:
        data = attendance_rows(connection)
        primary_target, secondary_target = get_attendance_targets(connection)
        quality = attendance_data_quality(connection)
    if subject:
        try:
            with _connection(ctx) as connection:
                selected = find_subject(connection, subject)
            data = [item for item in data if int(item["id"]) == int(selected["id"])]
        except ValueError as exc:
            _print_error(str(exc))
            raise typer.Exit(code=1) from exc

    if console.width < 100:
        for item in data:
            _compact_card(
                f"{item['name']}" + (f" ({item['code']})" if item.get("code") else ""),
                [("Semester", item.get("semester") or "Unassigned")],
            )
            for group, label in (("class", "Class"), ("lab", "Lab"), ("overall", "Overall")):
                summary = item[group]
                assert isinstance(summary, AttendanceSummary)
                pct = _percentage(summary)
                primary_buffer = "REVIEW" if attendance_requires_review(summary=summary) else _safety_label(summary.attended, summary.total, primary_target)
                secondary_buffer = "REVIEW" if attendance_requires_review(summary=summary) else _safety_label(summary.attended, summary.total, secondary_target)
                _compact_card(
                    label,
                    [("Attended / total", f"{summary.attended}/{summary.total}"),
                     ("Attendance", pct),
                     (f"{primary_target}% rule", primary_buffer),
                     (f"{secondary_target}% rule", secondary_buffer)],
                    title_style="bold",
                )
                if attendance_requires_review(summary=summary):
                    console.print(Text(
                        f"{item['name']}{_ui_separator()}{label}: DATA REVIEW "
                        f"({summary.invalid_records} invalid-date, {summary.unresolved_records} unresolved-identity, "
                        f"{summary.out_of_semester_records} out-of-semester record(s)); "
                        "percentage is trusted resolved sessions only.",
                        style="yellow",
                    ))
    else:
        table = Table(title="Attendance report", header_style="bold bright_cyan", border_style="bright_black")
        table.add_column("Subject", style="bold", no_wrap=False, overflow="fold", max_width=38)
        table.add_column("Type")
        table.add_column("A/T", justify="right")
        table.add_column("%", justify="right")
        table.add_column(f"{primary_target}% rule", justify="right")
        table.add_column(f"{secondary_target}% rule", justify="right")
        if not data:
            table.add_row("No subjects yet", _ui_dash(), _ui_dash(), _ui_dash(), _ui_dash(), _ui_dash())
        for item in data:
            for group, label in (("class", "Class"), ("lab", "Lab"), ("overall", "Overall")):
                summary = item[group]
                assert isinstance(summary, AttendanceSummary)
                pct = summary.percentage
                classification, style = classify_attendance(summary, primary_target, secondary_target)
                percentage = Text(_percentage(summary), style=style) if pct is not None else Text(_ui_dash(), style="dim")
                primary_buffer = "REVIEW" if attendance_requires_review(summary=summary) else _safety_label(summary.attended, summary.total, primary_target)
                secondary_buffer = "REVIEW" if attendance_requires_review(summary=summary) else _safety_label(summary.attended, summary.total, secondary_target)
                table.add_row(
                    Text(str(item["name"])), Text(label), Text(f"{summary.attended}/{summary.total}"), percentage,
                    Text(primary_buffer), Text(secondary_buffer),
                )
                if attendance_requires_review(summary=summary):
                    console.print(Text(
                        f"{item['name']}{_ui_separator()}{label}: DATA REVIEW "
                        f"({summary.invalid_records} invalid-date, {summary.unresolved_records} unresolved-identity, "
                        f"{summary.out_of_semester_records} out-of-semester record(s)); "
                        "percentage is trusted resolved sessions only.",
                        style="yellow",
                    ))
        console.print(table)
    console.print(Text(f"A/T = attended / total trusted resolved sessions. Class, lab, and overall buffers are separate. Targets are minimums ({primary_target}% and {secondary_target}%).", style="dim"))
    unresolved = len(quality.get("unresolved_legacy_ids", []))
    malformed = len(quality.get("malformed_ids", []))
    future = len(quality.get("future_ids", []))
    out_of_semester = len(quality.get("out_of_semester_ids", []))
    ambiguous_links = len(quality.get("ambiguous_linked_attendance_ids", []))
    inconsistent_links = len(quality.get("inconsistent_linked_attendance_ids", []))
    if attendance_requires_review(quality=quality):
        console.print(Text(
            f"Data review: {unresolved} unresolved legacy session ID(s), {malformed} malformed date(s), "
            f"{future} future date(s), {out_of_semester} outside recorded-semester boundary date(s), "
            f"{ambiguous_links} quarantined attendance link(s), {inconsistent_links} structurally inconsistent link(s). "
            "These records are excluded from trusted calculations.", style="yellow"))
        for label, record_key, occurrence_key in (
            ("Quarantined links", "ambiguous_linked_attendance_ids", "ambiguous_linked_occurrence_ids"),
            ("Inconsistent links", "inconsistent_linked_attendance_ids", "inconsistent_linked_occurrence_ids"),
        ):
            record_ids = quality.get(record_key, [])
            occurrence_ids = quality.get(occurrence_key, [])
            if record_ids:
                console.print(Text(
                    f"{label}: attendance records " + ", ".join(f"#{rid}" for rid in record_ids)
                    + ("; scheduled occurrences " + ", ".join(f"#{sid}" for sid in occurrence_ids) if occurrence_ids else ""),
                    style="yellow"))
        if malformed or future or out_of_semester:
            ids = sorted(set(quality.get("malformed_ids", [])) | set(quality.get("future_ids", [])) | set(quality.get("out_of_semester_ids", [])))
            line = Text("Attendance records needing date review: ")
            line.append(", ".join(f"#{record_id}" for record_id in ids))
            line.append(f"{_ui_separator()}correct with: pulse attendance edit ID --date YYYY-MM-DD", style="dim")
            console.print(line)
        if unresolved:
            line = Text("Legacy session identity unresolved: ")
            line.append(", ".join(f"#{record_id}" for record_id in quality.get("unresolved_legacy_ids", [])))
            line.append(f"{_ui_separator()}verify your timetable, then: pulse attendance reconcile ID --session N", style="dim")
            console.print(line)
    for item in data:
        q = item.get("quality", {})
        assert isinstance(q, dict)
        for key, label in (("class_unresolved", "class"), ("lab_unresolved", "lab"),
                           ("class_ambiguous_linked", "class quarantined-link"),
                           ("lab_ambiguous_linked", "lab quarantined-link"),
                           ("class_inconsistent_linked", "class inconsistent-link"),
                           ("lab_inconsistent_linked", "lab inconsistent-link")):
            ids = q.get(key, [])
            if ids:
                line = Text(f"{label.title()} records for {item['name']}: ")
                line.append(", ".join(f"#{rid}" for rid in ids), style="yellow")
                console.print(line)


@attendance_app.command("history")
def attendance_history_command(
    ctx: typer.Context,
    subject: str | None = typer.Option(None, "--subject", help="Filter by subject name."),
    limit: int = typer.Option(20, "--limit", min=1, max=500, help="Number of records to show."),
) -> None:
    """Show recent attendance entries, including stable record IDs."""
    try:
        with _connection(ctx) as connection:
            rows = attendance_history(connection, subject, limit)
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc
    if console.width < 140:
        if not rows:
            console.print(Text("No entries yet.", style="dim"))
        for row in rows:
            session_label = str(row["session_number"]) if row["session_number"] is not None else "Legacy / unresolved"
            _compact_card(
                f"Record #{row['record_id']} — Attendance",
                [("Date", row["occurred_on"]), ("Subject", row["subject"]),
                 ("Code", row["code"] or _ui_dash()), ("Type", row["kind"]),
                 ("Session", session_label), ("Status", str(row['status']).upper()),
                 ("Semester", row["semester"] or "Unassigned"), ("Note", row["note"])],
                title_style="bold cyan",
            )
    else:
        table = Table(title="Attendance history", header_style="bold bright_cyan", border_style="bright_black")
        table.add_column("ID", justify="right", style="cyan", width=2, no_wrap=True)
        table.add_column("Date", width=10, no_wrap=True)
        table.add_column("Subject", ratio=2, overflow="fold")
        table.add_column("Code", width=9, no_wrap=True)
        table.add_column("Type", width=4, no_wrap=True)
        table.add_column("Session", width=8, no_wrap=True)
        table.add_column("Status", width=8, no_wrap=True)
        detail_lines: list[Text] = []
        if not rows:
            table.add_row(_ui_dash(), _ui_dash(), "No entries yet", _ui_dash(), _ui_dash(), _ui_dash(), _ui_dash())
        for row in rows:
            status_style = "green" if row["status"] == "attended" else "red"
            session_label = str(row["session_number"]) if row["session_number"] is not None else "Legacy ?"
            table.add_row(
                str(row["record_id"]), Text(str(row["occurred_on"])), Text(str(row["subject"])),
                Text(str(row["code"] or _ui_dash())), Text(str(row["kind"])),
                Text(session_label, style="yellow" if row["session_number"] is None else ""),
                Text(str(row['status']).upper(), style=status_style),
            )
            details = Text(f"Record #{row['record_id']}{_ui_separator()}Semester: ", style="dim")
            details.append(str(row["semester"] or "Unassigned"))
            details.append(f"{_ui_separator()}Note: ", style="dim")
            details.append(str(row["note"]))
            detail_lines.append(details)
        console.print(table)
        for details in detail_lines:
            console.print(details)



@attendance_app.command("edit")
def attendance_edit_command(
    ctx: typer.Context,
    record_id: int = typer.Argument(..., min=1, help="Stable record ID from attendance history."),
    status: str | None = typer.Option(None, "--status", help="Correct to attended or skipped."),
    kind: str | None = typer.Option(None, "--kind", help="Correct to class or lab."),
    date_value: str | None = typer.Option(None, "--date", help="Correct date (YYYY-MM-DD)."),
    note: str | None = typer.Option(None, "--note", help="Replace the note; an empty string clears it."),
    session: int | None = typer.Option(None, "--session", min=1, help="Correct the daily session number."),
    unlink_scheduled_session: bool = typer.Option(False, "--unlink-scheduled-session", help="Unlink this record before correcting it. If the occurrence is quarantined or structurally inconsistent, its session identity is also cleared and must be explicitly reconciled."),
) -> None:
    """Correct selected fields on one attendance record without changing its ID."""
    try:
        corrected_date = date.fromisoformat(date_value) if date_value else None
        identity_reset = False
        with _connection(ctx) as connection:
            record = connection.execute(
                "SELECT id,subject_id,semester_id,kind,status,occurred_on,session_number,scheduled_session_id FROM attendance WHERE id=?",
                (record_id,),
            ).fetchone()
            if record is None:
                raise ValueError(f"Attendance record ID {record_id} was not found.")
            if unlink_scheduled_session and record["scheduled_session_id"] is not None:
                identity_reset = not assess_attendance_link_trust(connection, record).trusted
            edit_attendance(connection, record_id, status=status, kind=kind, occurred_on=corrected_date, note=note, session_number=session, unlink_scheduled_session=unlink_scheduled_session)
        console.print(Text(f"Corrected attendance record: #{record_id}", style="green"))
        if identity_reset:
            console.print(Text(
                "The former schedule link was not trustworthy, so the session identity was returned to unresolved. "
                "After reviewing the original attendance source, explicitly reconcile it with: "
                f"pulse attendance reconcile {record_id} --session N. The record remains excluded from trusted totals until then.",
                style="yellow",
            ))
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@attendance_app.command("reconcile")
def attendance_reconcile_command(
    ctx: typer.Context,
    record_id: int = typer.Argument(..., min=1),
    session: int = typer.Option(..., "--session", min=1, help="Verified session number for this legacy record."),
) -> None:
    """Assign an explicit session identity to one unresolved legacy record."""
    try:
        with _connection(ctx) as connection:
            reconcile_attendance_session(connection, record_id, session)
        console.print(Text(f"Reconciled attendance record #{record_id} as session {session}.", style="green"))
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@attendance_app.command("link")
def attendance_link_command(
    ctx: typer.Context,
    record_id: int = typer.Argument(..., min=1, help="Existing completed attendance record ID."),
    scheduled_session_id: int = typer.Argument(..., min=1, help="Scheduled occurrence ID to link."),
) -> None:
    """Explicitly link an existing resolved attendance record without creating another row."""
    try:
        with _connection(ctx) as connection:
            link_attendance_to_scheduled_session(connection, record_id, scheduled_session_id)
        console.print(Text(f"Linked attendance record #{record_id} to scheduled occurrence #{scheduled_session_id}.", style="green"))
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@attendance_app.command("reconcile-semester")
def attendance_reconcile_semester_command(
    ctx: typer.Context,
    record_id: int = typer.Argument(..., min=1),
    semester: str = typer.Option(..., "--semester", help="Semester reviewed against the academic date range."),
) -> None:
    """Explicitly assign or correct a historical semester snapshot after manual review."""
    try:
        with _connection(ctx) as connection:
            semester_id = int(find_semester(connection, semester)["id"])
            reconcile_attendance_semester(connection, record_id, semester_id)
        console.print(Text(f"Updated attendance record #{record_id} to reviewed semester {semester!r}.", style="green"))
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc


@attendance_app.command("delete")
def attendance_delete_command(
    ctx: typer.Context,
    record_id: int = typer.Argument(..., min=1, help="Stable record ID from attendance history."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm deletion without an interactive prompt."),
) -> None:
    """Delete exactly one attendance record; confirmation is required by default."""
    if not yes:
        typer.confirm(f"Permanently delete attendance record #{record_id}?", abort=True)
    try:
        with _connection(ctx) as connection:
            delete_attendance(connection, record_id)
        console.print(Text(f"Deleted attendance record: #{record_id}", style="yellow"))
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


# ---------------------------------------------------------------------------
# Attendance policy configuration
# ---------------------------------------------------------------------------


@config_app.command("attendance")
def config_attendance(
    ctx: typer.Context,
    primary: int | None = typer.Option(None, "--primary", min=1, max=99, help="Primary minimum attendance percentage."),
    secondary: int | None = typer.Option(None, "--secondary", min=1, max=99, help="Secondary warning threshold, lower than primary."),
) -> None:
    """Display or update the two attendance thresholds (defaults: 85 and 75)."""
    try:
        with _connection(ctx) as connection:
            current_primary, current_secondary = get_attendance_targets(connection)
            if primary is not None or secondary is not None:
                current_primary, current_secondary = set_attendance_targets(
                    connection,
                    primary if primary is not None else current_primary,
                    secondary if secondary is not None else current_secondary,
                )
        console.print(Text("Attendance thresholds", style="bold bright_cyan"))
        console.print(Text(f"Primary minimum:   {current_primary}%", style="green"))
        console.print(Text(f"Secondary warning: {current_secondary}%", style="yellow"))
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


# ---------------------------------------------------------------------------
# Local backups and schema migrations
# ---------------------------------------------------------------------------


@app.command("backup", rich_help_panel="Recovery and maintenance")
def backup_command(
    ctx: typer.Context,
    destination: Path = typer.Argument(..., help="Legacy SQLite backup destination (.db/.sqlite file)."),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing SQLite backup file."),
) -> None:
    """Create the legacy SQLite backup when no portable subcommand is selected."""
    try:
        result = backup_database(_db_path(ctx), destination, overwrite=force)
        output = Text("Backup created and validated: ", style="green")
        output.append(str(result))
        console.print(output)
    except (PulseDatabaseError, OSError) as exc:
        _print_error(str(exc))
        raise typer.Exit(code=2) from exc


@app.command("restore", rich_help_panel="Recovery and maintenance")
def restore_command(
    ctx: typer.Context,
    source: Path = typer.Argument(..., help="Existing PulseCLI SQLite backup."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm replacing the active database."),
) -> None:
    """Validate a backup, preserve the current database, and restore atomically."""
    if not yes:
        typer.confirm(
            f"Restore '{source}' over '{_db_path(ctx)}'? A pre-restore safety copy will be kept.",
            abort=True,
        )
    try:
        restored, safety_copy = restore_database(source, _db_path(ctx), keep_current=True)
        output = Text("Database restored and validated: ", style="green")
        output.append(str(restored))
        console.print(output)
        if safety_copy:
            previous = Text("Previous database preserved at: ", style="cyan")
            previous.append(str(safety_copy))
            console.print(previous)
    except (PulseDatabaseError, OSError) as exc:
        _print_error(str(exc))
        raise typer.Exit(code=2) from exc


@db_app.command("status")
def database_status(ctx: typer.Context) -> None:
    """Show schema version and the applied migration ledger."""
    try:
        with get_readonly_connection(_db_path(ctx)) as connection:
            rows = schema_status(connection)
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    except PulseDatabaseError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=2) from exc
    db_line = Text("Database: ", style="cyan")
    db_line.append(str(_db_path(ctx)))
    console.print(db_line)
    console.print(Text(f"Schema: {version} / {LATEST_SCHEMA_VERSION}", style="bold green"))
    table = Table(title="Applied migrations", header_style="bold bright_cyan", border_style="bright_black")
    table.add_column("Version", justify="right")
    table.add_column("Migration")
    table.add_column("Applied at")
    if not rows:
        table.add_row(_ui_dash(), "No migration records", _ui_dash())
    for row in rows:
        table.add_row(str(row["version"]), str(row["name"]), str(row["applied_at"]))
    console.print(table)


@db_app.command("migrate")
def database_migrate(ctx: typer.Context) -> None:
    """Apply any pending schema migrations safely."""
    with _connection(ctx) as connection:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    console.print(Text(f"Database migrations complete. Schema version {version}.", style="green"))


# ---------------------------------------------------------------------------
# Timetable and attendance forecasting (M02)
# ---------------------------------------------------------------------------


@timetable_rule_app.command("add")
def timetable_rule_add(
    ctx: typer.Context,
    subject: str = typer.Argument(..., help="Subject already assigned to the selected semester."),
    weekday: int = typer.Option(..., "--weekday", min=1, max=7, help="ISO weekday: Monday=1 through Sunday=7."),
    start: str = typer.Option(..., "--start", help="Canonical local start time HH:MM."),
    end: str = typer.Option(..., "--end", help="Canonical local end time HH:MM."),
    kind: str = typer.Option("class", "--kind", help="Session kind: class or lab."),
    semester: str | None = typer.Option(None, "--semester", help="Semester name; defaults to the subject assignment."),
    active_from: str | None = typer.Option(None, "--active-from", help="Inclusive active date; defaults to semester start."),
    active_through: str | None = typer.Option(None, "--active-through", help="Inclusive active date; defaults to semester end."),
    room: str | None = typer.Option(None, "--room", help="Optional room/location."),
    note: str | None = typer.Option(None, "--note", help="Optional note."),
) -> None:
    """Add one recurring weekly class or lab rule."""
    try:
        with _connection(ctx) as connection:
            semester_id = _resolve_semester_id(connection, semester) if semester else None
            rule_id, warnings = add_rule(
                connection, subject, weekday=weekday, starts_at=start, ends_at=end,
                kind=kind, semester_id=semester_id, active_from=active_from,
                active_through=active_through, room=room, note=note,
            )
            row = connection.execute("SELECT sem.name FROM timetable_rules r JOIN semesters sem ON sem.id=r.semester_id WHERE r.id=?", (rule_id,)).fetchone()
        console.print(Text(f"Added recurring rule #{rule_id}: {subject}{_ui_separator()}{row['name']}{_ui_separator()}weekday {weekday}{_ui_separator()}{_ui_time_range(start, end)} ({kind}).", style="green"))
        for warning in warnings:
            console.print(Text("Overlap warning: " + warning, style="yellow"))
        console.print(Text("Run 'pulse timetable generate' to materialize the whole semester. No attendance was created.", style="dim"))
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@timetable_rule_app.command("list")
def timetable_rule_list(ctx: typer.Context, semester: str | None = typer.Option(None, "--semester")) -> None:
    """List recurring rules, including disabled rules."""
    try:
        with _connection(ctx) as connection:
            semester_id = _resolve_semester_id(connection, semester) if semester else None
            rows = list_rules(connection, semester_id)
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc
    table = Table(title="Recurring timetable rules", header_style="bold bright_cyan", border_style="bright_black")
    for column in ("ID", "Semester", "Subject", "Day", "Time", "Kind", "Active range", "Enabled", "Room"):
        table.add_column(column)
    day_names = ("", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    for row in rows:
        table.add_row(str(row['id']), Text(str(row['semester_name'])), Text(str(row['subject_name'])),
                      day_names[int(row['weekday'])], _ui_time_range(row['starts_at'], row['ends_at']), str(row['kind']),
                      f"{row['active_from']}{_ui_arrow()}{row['active_through']}", "Yes" if row['is_enabled'] else "No",
                      Text(str(row['room'] or _ui_dash())))
    if not rows:
        table.add_row(_ui_dash(), _ui_dash(), "No rules", _ui_dash(), _ui_dash(), _ui_dash(), _ui_dash(), _ui_dash(), _ui_dash())
    console.print(table)


@timetable_rule_app.command("edit")
def timetable_rule_edit(
    ctx: typer.Context,
    rule_id: int = typer.Argument(..., min=1),
    weekday: int | None = typer.Option(None, "--weekday", min=1, max=7),
    start: str | None = typer.Option(None, "--start"),
    end: str | None = typer.Option(None, "--end"),
    kind: str | None = typer.Option(None, "--kind"),
    active_from: str | None = typer.Option(None, "--active-from"),
    active_through: str | None = typer.Option(None, "--active-through"),
    room: str | None = typer.Option(None, "--room", help="Pass an empty string to clear the room."),
    note: str | None = typer.Option(None, "--note", help="Pass an empty string to clear the note."),
) -> None:
    """Edit a rule only before any of its occurrences have been materialized."""
    try:
        with _connection(ctx) as connection:
            edit_rule(connection, rule_id, weekday=weekday, starts_at=start, ends_at=end,
                      kind=kind, active_from=active_from, active_through=active_through,
                      room=room, note=note)
        console.print(Text(f"Updated timetable rule #{rule_id}. Regenerate the semester timetable before forecasting.", style="green"))
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc


@timetable_rule_app.command("disable")
def timetable_rule_disable(ctx: typer.Context, rule_id: int = typer.Argument(..., min=1)) -> None:
    """Disable a rule that has not yet produced materialized occurrences."""
    try:
        with _connection(ctx) as connection:
            disable_rule(connection, rule_id)
        console.print(Text(f"Disabled timetable rule #{rule_id}.", style="yellow"))
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc


@timetable_rule_app.command("enable")
def timetable_rule_enable(ctx: typer.Context, rule_id: int = typer.Argument(..., min=1)) -> None:
    """Enable a rule that has not yet produced materialized occurrences."""
    try:
        with _connection(ctx) as connection:
            enable_rule(connection, rule_id)
        console.print(Text(f"Enabled timetable rule #{rule_id}. Regenerate the semester timetable before forecasting.", style="green"))
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc


@timetable_app.command("generate")
def timetable_generate(ctx: typer.Context, semester: str | None = typer.Option(None, "--semester")) -> None:
    """Generate all recurring occurrences across one inclusive semester date range."""
    try:
        with _connection(ctx) as connection:
            semester_id = _resolve_semester_id(connection, semester)
            summary = generate_timetable(connection, semester_id)
        console.print(Text(
            f"Timetable generated for {summary['covered_from']} through {summary['covered_through']}: "
            f"{summary['inserted']} new occurrence(s), {summary['total']} total. Re-running is safe; attendance was not created.",
            style="green",
        ))
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc


@timetable_app.command("week")
def timetable_week(ctx: typer.Context, date_value: str | None = typer.Option(None, "--date", help="Any date in the week; defaults to today.")) -> None:
    """Show all scheduled and cancelled occurrences in the host-local week."""
    try:
        reference = parse_date_input(date_value, "Week date") if date_value else date.today()
        with _connection(ctx) as connection:
            rows = week_sessions(connection, reference)
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc
    if console.width < 140:
        console.print(Text("Timetable week", style="bold bright_cyan"))
        if not rows:
            console.print(Text("No scheduled occurrences for this week.", style="dim"))
        for row in rows:
            status = "CANCELLED" if row['status'] == 'cancelled' else ("COMPLETED" if row['attendance_id'] is not None else "SCHEDULED")
            _compact_card(
                f"Occurrence #{row['id']}",
                [("Date", row['scheduled_on']), ("Time", _ui_time_range(row['starts_at'], row['ends_at'])),
                 ("Subject", row['subject_name']), ("Kind", row['kind']),
                 ("Status", status), ("Room", row['room'] or _ui_dash()),
                 ("Attendance record ID", f"#{row['attendance_id']}" if row['attendance_id'] else "none")],
                title_style="bold cyan",
            )
    else:
        table = Table(title="Timetable week", header_style="bold bright_cyan", border_style="bright_black")
        for name in ("ID", "Date", "Time", "Subject", "Kind", "Status", "Room"):
            table.add_column(name)
        for row in rows:
            status = "CANCELLED" if row['status'] == 'cancelled' else ("COMPLETED" if row['attendance_id'] is not None else "SCHEDULED")
            table.add_row(str(row['id']), str(row['scheduled_on']), _ui_time_range(row['starts_at'], row['ends_at']),
                          Text(str(row['subject_name'])), Text(str(row['kind'])), status, Text(str(row['room'] or _ui_dash())))
        if not rows:
            table.add_row(_ui_dash(), _ui_dash(), _ui_dash(), "No scheduled occurrences", _ui_dash(), _ui_dash(), _ui_dash())
        console.print(table)



@timetable_app.command("calendar")
def timetable_calendar(
    ctx: typer.Context,
    month: str = typer.Option(date.today().strftime("%Y-%m"), "--month", help="Calendar month in YYYY-MM format."),
    semester: str | None = typer.Option(None, "--semester"),
) -> None:
    """Show materialized occurrences for a calendar month."""
    try:
        if len(month) != 7 or month[4:5] != "-" or not month[:4].isdigit() or not month[5:].isdigit():
            raise ValueError("Month must use YYYY-MM format.")
        year, month_number = int(month[:4]), int(month[5:])
        with _connection(ctx) as connection:
            semester_id = _resolve_semester_id(connection, semester) if semester else None
            rows = calendar_sessions(connection, year, month_number, semester_id=semester_id)
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc
    if console.width < 140:
        console.print(Text(f"Timetable calendar{_ui_separator()}{month}", style="bold bright_cyan"))
        if not rows:
            console.print(Text("No scheduled occurrences for this month.", style="dim"))
        for row in rows:
            state = "CANCELLED" if row['status'] == 'cancelled' else ("COMPLETED" if row['attendance_id'] is not None else "SCHEDULED")
            _compact_card(
                f"Occurrence #{row['id']}",
                [("Date", row['scheduled_on']), ("Time", _ui_time_range(row['starts_at'], row['ends_at'])),
                 ("Subject", row['subject_name']), ("Kind", row['kind']),
                 ("State", state), ("Origin", row['origin']),
                 ("Attendance record ID", f"#{row['attendance_id']}" if row['attendance_id'] else "none")],
                title_style="bold cyan",
            )
    else:
        table = Table(title=f"Timetable calendar{_ui_separator()}{month}", header_style="bold bright_cyan", border_style="bright_black")
        for name in ("ID", "Date", "Time", "Subject", "Kind", "State", "Origin"):
            table.add_column(name)
        for row in rows:
            state = "CANCELLED" if row['status'] == 'cancelled' else ("COMPLETED" if row['attendance_id'] is not None else "SCHEDULED")
            table.add_row(str(row['id']), str(row['scheduled_on']), _ui_time_range(row['starts_at'], row['ends_at']),
                          Text(str(row['subject_name'])), Text(str(row['kind'])), state, Text(str(row['origin'])))
        if not rows:
            table.add_row(_ui_dash(), _ui_dash(), _ui_dash(), "No scheduled occurrences", _ui_dash(), _ui_dash(), _ui_dash())
        console.print(table)



@timetable_holiday_app.command("add")
def timetable_holiday_add(
    ctx: typer.Context,
    holiday_date: str = typer.Argument(..., help="Canonical YYYY-MM-DD date."),
    semester: str | None = typer.Option(None, "--semester"),
    label: str = typer.Option("Holiday", "--label"),
) -> None:
    """Add a semester-wide holiday and cancel eligible, not-yet-completed occurrences."""
    try:
        parsed = parse_date_input(holiday_date, "Holiday date")
        with _connection(ctx) as connection:
            semester_id = _resolve_semester_id(connection, semester)
            holiday_id, cancelled = add_holiday(connection, semester_id, parsed, label)
        console.print(Text(f"Added holiday #{holiday_id} on {parsed.isoformat()}; cancelled {len(cancelled)} occurrence(s).", style="green"))
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc


@timetable_holiday_app.command("list")
def timetable_holiday_list(ctx: typer.Context, semester: str | None = typer.Option(None, "--semester")) -> None:
    """List semester holidays."""
    try:
        with _connection(ctx) as connection:
            semester_id = _resolve_semester_id(connection, semester) if semester else None
            rows = list_holidays(connection, semester_id)
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc
    table = Table(title="Semester holidays", header_style="bold bright_cyan", border_style="bright_black")
    table.add_column("ID"); table.add_column("Semester"); table.add_column("Date"); table.add_column("Label")
    for row in rows:
        table.add_row(str(row['id']), Text(str(row['semester_name'])), str(row['holiday_on']), Text(str(row['label'])))
    if not rows:
        table.add_row(_ui_dash(), _ui_dash(), "No holidays", _ui_dash())
    console.print(table)


@timetable_session_app.command("add")
def timetable_session_add(
    ctx: typer.Context,
    subject: str = typer.Argument(...),
    date_value: str = typer.Option(..., "--date"),
    start: str = typer.Option(..., "--start"),
    end: str = typer.Option(..., "--end"),
    kind: str = typer.Option("class", "--kind"),
    semester: str | None = typer.Option(None, "--semester"),
    room: str | None = typer.Option(None, "--room"),
    note: str | None = typer.Option(None, "--note"),
) -> None:
    """Add a one-off class or lab without modifying recurring rules."""
    try:
        day = parse_date_input(date_value, "Scheduled date")
        with _connection(ctx) as connection:
            semester_id = _resolve_semester_id(connection, semester) if semester else None
            session_id = add_additional_session(connection, subject, scheduled_on=day, starts_at=start,
                                                 ends_at=end, kind=kind, semester_id=semester_id, room=room, note=note)
        console.print(Text(f"Added one-off scheduled occurrence #{session_id} on {day.isoformat()}; no attendance was created.", style="green"))
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc


@timetable_session_app.command("list")
def timetable_session_list(
    ctx: typer.Context,
    semester: str | None = typer.Option(None, "--semester"),
    from_date: str | None = typer.Option(None, "--from-date"),
    through_date: str | None = typer.Option(None, "--through-date"),
) -> None:
    """List materialized scheduled occurrences, including cancellations."""
    try:
        start = parse_date_input(from_date, "Start date") if from_date else None
        end = parse_date_input(through_date, "End date") if through_date else None
        with _connection(ctx) as connection:
            semester_id = _resolve_semester_id(connection, semester) if semester else None
            rows = scheduled_sessions(connection, semester_id=semester_id, starts_on=start, ends_on=end)
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc
    if console.width < 160:
        console.print(Text("Scheduled occurrences", style="bold bright_cyan"))
        if not rows:
            console.print(Text("No scheduled occurrences.", style="dim"))
        for row in rows:
            status = "CANCELLED" if row['status'] == 'cancelled' else ("COMPLETED" if row['attendance_id'] is not None else "SCHEDULED")
            _compact_card(
                f"Occurrence #{row['id']}",
                [("Date", row['scheduled_on']), ("Time", _ui_time_range(row['starts_at'], row['ends_at'])),
                 ("Subject", row['subject_name']), ("Kind", row['kind']), ("Status", status),
                 ("Origin", row['origin']),
                 ("Replaces", f"#{row['replaces_session_id']}" if row['replaces_session_id'] else "none"),
                 ("Room", row['room'] or _ui_dash()),
                 ("Note / reason", row['cancellation_reason'] or row['note'] or _ui_dash()),
                 ("Attendance record ID", f"#{row['attendance_id']}" if row['attendance_id'] else "none")],
                title_style="bold cyan",
            )
    else:
        table = Table(title="Scheduled occurrences", header_style="bold bright_cyan", border_style="bright_black")
        for col in ("ID", "Date", "Time", "Subject", "Kind", "Status", "Origin", "Replaces", "Room", "Note / reason"):
            table.add_column(col)
        for row in rows:
            status = "CANCELLED" if row['status'] == 'cancelled' else ("COMPLETED" if row['attendance_id'] is not None else "SCHEDULED")
            table.add_row(str(row['id']), str(row['scheduled_on']), _ui_time_range(row['starts_at'], row['ends_at']),
                          Text(str(row['subject_name'])), Text(str(row['kind'])), status, Text(str(row['origin'])),
                          f"#{row['replaces_session_id']}" if row['replaces_session_id'] else _ui_dash(),
                          Text(str(row['room'] or _ui_dash())), Text(str(row['cancellation_reason'] or row['note'] or _ui_dash())))
        if not rows:
            table.add_row(_ui_dash(), _ui_dash(), _ui_dash(), "No scheduled occurrences", _ui_dash(), _ui_dash(), _ui_dash(), _ui_dash(), _ui_dash(), _ui_dash())
        console.print(table)



@timetable_session_app.command("cancel")
def timetable_session_cancel(
    ctx: typer.Context,
    session_id: int = typer.Argument(..., min=1),
    reason: str = typer.Option(..., "--reason", help="Why this occurrence was cancelled."),
) -> None:
    """Cancel one occurrence without creating a skipped attendance record."""
    try:
        with _connection(ctx) as connection:
            cancel_session(connection, session_id, reason)
        console.print(Text(f"Cancelled scheduled occurrence #{session_id}; no absence was recorded.", style="yellow"))
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc


@timetable_session_app.command("reschedule")
def timetable_session_reschedule(
    ctx: typer.Context,
    session_id: int = typer.Argument(..., min=1),
    date_value: str = typer.Option(..., "--date"),
    start: str = typer.Option(..., "--start"),
    end: str = typer.Option(..., "--end"),
    reason: str = typer.Option("Rescheduled by user", "--reason"),
) -> None:
    """Cancel an original occurrence and create one linked replacement atomically."""
    try:
        day = parse_date_input(date_value, "Replacement date")
        with _connection(ctx) as connection:
            replacement_id = reschedule_session(connection, session_id, scheduled_on=day,
                                                starts_at=start, ends_at=end, reason=reason)
        console.print(Text(f"Occurrence #{session_id} was cancelled and replaced by #{replacement_id} on {day.isoformat()}.", style="green"))
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc


@forecast_app.callback()
def forecast_default(
    ctx: typer.Context,
    semester: str | None = typer.Option(None, "--semester", help="Semester name; defaults to current semester."),
    subject: str | None = typer.Option(None, "--subject", help="Limit to one subject."),
    kind: str | None = typer.Option(None, "--kind", help="class or lab; omit for overall, class and lab views."),
    target: int = typer.Option(85, "--target", min=1, max=99, help="Hypothetical planning target percentage, not official college policy."),
) -> None:
    """Show a read-only current-date semester-end forecast."""
    if ctx.invoked_subcommand is not None:
        return
    try:
        with _readonly_connection(ctx) as connection:
            semester_id = _resolve_semester_id(connection, semester)
            subject_id = int(find_subject(connection, subject)["id"]) if subject else None
            scopes = [kind] if kind else ["class", "lab", None]
            results = [build_forecast(connection, semester_id, target=target, subject_id=subject_id, kind=scope)
                       for scope in scopes]
            semester_row = connection.execute("SELECT name FROM semesters WHERE id=?", (semester_id,)).fetchone()
        title = str(semester_row["name"])
        if subject:
            title += f"{_ui_separator()}{subject}"
        console.print(Text(f"Attendance forecast{_ui_separator()}{title}{_ui_separator()}as of {date.today().isoformat()}", style="bold cyan"))
        for result, scope in zip(results, scopes):
            _render_forecast_result(result, scope.title() if scope else "Overall")
        console.print(Text("All targets are hypothetical mathematical planning assumptions, not official college policy. Forecast reads do not modify the database.", style="dim"))
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc


@forecast_app.command("scenario")
def forecast_scenario(
    ctx: typer.Context,
    subject: str = typer.Argument(..., help="Subject assigned to the selected semester or with historical semester snapshots."),
    attend: int = typer.Option(..., "--attend", min=0, help="Hypothetical future attended sessions."),
    skip: int = typer.Option(..., "--skip", min=0, help="Hypothetical future skipped sessions."),
    semester: str | None = typer.Option(None, "--semester"),
    kind: str | None = typer.Option(None, "--kind", help="class, lab, or omit for overall."),
    target: int = typer.Option(85, "--target", min=1, max=99, help="Hypothetical planning target percentage."),
) -> None:
    """Evaluate explicitly modeled future outcomes without saving them."""
    try:
        with _readonly_connection(ctx) as connection:
            semester_id = _resolve_semester_id(connection, semester)
            subject_row = find_subject(connection, subject)
            result = build_forecast(connection, semester_id, target=target,
                                    subject_id=int(subject_row["id"]), kind=kind)
            scenario = calculate_scenario(result.attended, result.completed, result.remaining,
                                          target, attend, skip)
        _render_forecast_result(result, f"{subject}{_ui_separator()}{kind or 'overall'}")
        state = "PARTIAL SCENARIO" if scenario.partial else "FULL REMAINING SCENARIO"
        console.print(Text(
            f"{state}: {scenario.modeled_attended} attended + {scenario.modeled_skipped} skipped "
            f"{_ui_arrow().strip()}{scenario.projected_attended}/{scenario.projected_total} modeled sessions.",
            style="bold cyan",
        ))
        if scenario.no_data:
            console.print(Text("No modeled completed or hypothetical sessions are available.", style="dim"))
        else:
            console.print(Text(
                f"Modeled subset reaches {target}%: {'YES' if scenario.meets_target else 'NO'}. "
                f"Unmodeled scheduled sessions excluded from this scenario: {scenario.unmodeled_remaining}.",
                style="yellow" if scenario.partial or not result.definitive else ("green" if scenario.meets_target else "yellow"),
            ))
            if scenario.partial:
                console.print(Text("This is a partial hypothetical ratio, not a definitive semester-end result.", style="dim"))
            if not result.definitive:
                console.print(Text("Source data requires review; do not treat this scenario as a definitive projection.", style="yellow"))
        console.print(Text("Scenario values are temporary planning assumptions and were not written to attendance records.", style="dim"))
    except ValueError as exc:
        _print_error(str(exc)); raise typer.Exit(code=1) from exc


# ---------------------------------------------------------------------------
# Study tools and dashboard — preserved from the previous release
# ---------------------------------------------------------------------------


@study_app.command("timer")
def study_timer(
    ctx: typer.Context,
    topic: str = typer.Argument(..., help="What you are studying, e.g. Python, C++, Mathematics."),
    minutes: int = typer.Option(25, "--minutes", min=1, max=240, help="Focus duration in minutes."),
    break_minutes: int = typer.Option(5, "--break-minutes", min=0, max=60, help="Break after focus; set 0 to disable."),
) -> None:
    """Run a Pomodoro focus timer and save actual focus time to SQLite."""
    try:
        with _connection(ctx) as connection:
            run_pomodoro(connection, console, topic, minutes, break_minutes, ascii_output=ASCII_MODE)
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@study_app.command("log")
def study_log(
    ctx: typer.Context,
    topic: str = typer.Argument(..., help="Study topic, e.g. Python."),
    minutes: int = typer.Argument(..., min=1, help="Duration in minutes."),
    date_value: str | None = typer.Option(None, "--date", help="Session date in YYYY-MM-DD format."),
) -> None:
    """Manually add a study session."""
    try:
        session_date = date.fromisoformat(date_value) if date_value else date.today()
        with _connection(ctx) as connection:
            log_manual_session(connection, topic, minutes, session_date)
        output = Text(f"Logged {minutes} minute(s) of ")
        output.append(topic.strip(), style="bold")
        output.append(f" on {session_date.isoformat()}.")
        output.stylize("green", 0, len(output))
        console.print(output)
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@study_app.command("history")
def study_history_command(
    ctx: typer.Context,
    limit: int = typer.Option(20, "--limit", min=1, max=500, help="Number of records to show."),
) -> None:
    """Show saved study records, including stable IDs and entry method."""
    try:
        with _connection(ctx) as connection:
            rows = study_history(connection, limit)
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc
    if console.width < 100:
        if not rows:
            console.print(Text("No study sessions logged.", style="dim"))
        for row in rows:
            duration = row["duration_seconds"]
            minutes = str(duration // 60) if isinstance(duration, int) and not isinstance(duration, bool) else "Invalid"
            clocks = _ui_dash()
            if row["started_at"] or row["ended_at"]:
                clocks = f"{row['started_at'] or '??'}{_ui_arrow()}{row['ended_at'] or '??'}"
            _compact_card(
                f"Study record #{row['id']}",
                [("Date", row["session_date"]), ("Topic", row["topic"]),
                 ("Minutes", minutes), ("Method", row["entry_method"] or "legacy"),
                 ("Clock timestamps", clocks)],
                title_style="bold cyan",
            )
    else:
        table = Table(title="Study history", header_style="bold bright_cyan", border_style="bright_black")
        table.add_column("ID", justify="right", style="cyan")
        table.add_column("Date")
        table.add_column("Topic", overflow="fold")
        table.add_column("Minutes", justify="right")
        table.add_column("Method")
        table.add_column("Clock timestamps")
        if not rows:
            table.add_row(_ui_dash(), _ui_dash(), "No study sessions logged", _ui_dash(), _ui_dash(), _ui_dash())
        for row in rows:
            duration = row["duration_seconds"]
            minutes = str(duration // 60) if isinstance(duration, int) and not isinstance(duration, bool) else "Invalid"
            clocks = _ui_dash()
            if row["started_at"] or row["ended_at"]:
                clocks = f"{row['started_at'] or '??'}{_ui_arrow()}{row['ended_at'] or '??'}"
            method = str(row["entry_method"] or "legacy")
            table.add_row(str(row["id"]), Text(str(row["session_date"])), Text(str(row["topic"])), minutes, method, Text(clocks))
        console.print(table)



@study_app.command("edit")
def study_edit_command(
    ctx: typer.Context,
    record_id: int = typer.Argument(..., min=1, help="Stable ID shown by pulse study history."),
    topic: str | None = typer.Option(None, "--topic", help="Correct topic."),
    minutes: int | None = typer.Option(None, "--minutes", min=1, max=1440, help="Correct manual/eligible legacy duration."),
    date_value: str | None = typer.Option(None, "--date", help="Correct date (YYYY-MM-DD)."),
) -> None:
    """Correct a manual or safe legacy study record; measured timer data is immutable."""
    try:
        corrected_day = date.fromisoformat(date_value) if date_value else None
        with _connection(ctx) as connection:
            edit_study_session(connection, record_id, topic=topic, minutes=minutes, session_date=corrected_day)
        console.print(Text(f"Corrected study record: #{record_id}", style="green"))
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@study_app.command("delete")
def study_delete_command(
    ctx: typer.Context,
    record_id: int = typer.Argument(..., min=1, help="Stable ID shown by pulse study history."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm deletion without an interactive prompt."),
) -> None:
    """Delete exactly one study record; confirmation is required by default."""
    if not yes:
        typer.confirm(f"Permanently delete study record #{record_id}?", abort=True)
    try:
        with _connection(ctx) as connection:
            delete_study_session(connection, record_id)
        console.print(Text(f"Deleted study record: #{record_id}", style="yellow"))
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@study_app.command("report")
def study_report(
    ctx: typer.Context,
    days: int = typer.Option(7, "--days", min=1, max=90, help="Look-back period in days."),
) -> None:
    """Show study time grouped by topic for the selected period."""
    end = date.today()
    start = end - timedelta(days=days - 1)
    with _connection(ctx) as connection:
        rows = study_totals_by_topic(connection, start, end)
        quality = study_data_quality(connection)
    total = sum(int(row["seconds"]) for row in rows)
    if console.width < 100:
        console.print(Text(f"Study report{_ui_separator()}{start.isoformat()} to {end.isoformat()}", style="bold bright_cyan"))
        if not rows:
            console.print(Text("No study sessions logged.", style="dim"))
        for row in rows:
            _compact_card(str(row["topic"]),
                          [("Total time", format_duration(int(row["seconds"]))), ("Sessions", row["sessions"])],
                          title_style="bold")
        if rows:
            console.print(Text(f"TOTAL: {format_duration(total)} across {sum(int(row['sessions']) for row in rows)} session(s).", style="bold bright_cyan"))
    else:
        table = Table(title=f"Study report{_ui_separator()}{start.isoformat()} to {end.isoformat()}", header_style="bold bright_cyan", border_style="bright_black")
        table.add_column("Topic", style="bold")
        table.add_column("Total time", justify="right")
        table.add_column("Sessions", justify="right")
        if not rows:
            table.add_row("No study sessions logged", _ui_dash(), _ui_dash())
        else:
            for row in rows:
                table.add_row(Text(str(row["topic"])), format_duration(int(row["seconds"])), str(row["sessions"]))
            table.add_section()
            table.add_row("TOTAL", Text(format_duration(total), style="bold bright_cyan"), "")
        console.print(table)
    invalid_ids = quality.get("invalid_ids", [])
    future_ids = quality.get("future_ids", [])
    if invalid_ids or future_ids:
        console.print(Text(
            f"Study data review: {len(invalid_ids)} malformed/inconsistent and {len(future_ids)} future-dated record(s) excluded.",
            style="yellow",
        ))
        ids = sorted(set(invalid_ids) | set(future_ids))
        line = Text("Study records needing review: ")
        line.append(", ".join(f"#{record_id}" for record_id in ids))
        line.append(f"{_ui_separator()}inspect with: pulse study history; correct with pulse study edit ID --date YYYY-MM-DD or delete after review", style="dim")
        console.print(line)


@app.command("stats", rich_help_panel="Daily activity")
def stats(
    ctx: typer.Context,
    days: int = typer.Option(7, "--days", min=1, max=90, help="Dashboard window in days."),
) -> None:
    """Render attendance warnings, study chart, and streaks."""
    try:
        with _connection(ctx) as connection:
            report = build_weekly_stats(connection, days)
        render_dashboard(console, report, ascii_output=ASCII_MODE)
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


# ---------------------------------------------------------------------------
# Read-only M03 analytics, versioned exports, and portable backup packages
# ---------------------------------------------------------------------------

def _parse_report_date(value: str | None, label: str) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} must be canonical YYYY-MM-DD text.")
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be a valid canonical YYYY-MM-DD date.") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{label} must use canonical YYYY-MM-DD representation.")
    return parsed


def _analytics_material(
    ctx: typer.Context, *, semester_name: str, subject_name: str | None = None,
    kind: str | None = None, date_from_text: str | None = None, date_through_text: str | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    normalized_kind = kind.strip().casefold() if isinstance(kind, str) else None
    if normalized_kind not in (None, "class", "lab"):
        raise ValueError("Kind must be 'class' or 'lab'.")
    first_input = _parse_report_date(date_from_text, "--from")
    last_input = _parse_report_date(date_through_text, "--through")
    with _readonly_connection(ctx) as connection:
        semester_id = _resolve_semester_id(connection, semester_name)
        semester = connection.execute(
            "SELECT starts_on,ends_on FROM semesters WHERE id=?", (semester_id,)
        ).fetchone()
        first, last = validate_date_range(
            first_input, last_input, semester_start=semester["starts_on"],
            semester_end=semester["ends_on"],
        )
        subject_id = int(find_subject(connection, subject_name)["id"]) if subject_name else None
        snapshot = load_analytics_snapshot(
            connection, semester_id, subject_id=subject_id, kind=normalized_kind,
            date_from=first, date_through=last, as_of=date.today(),
            reference_datetime=datetime.now().astimezone(),
        )
        report = build_analytics(snapshot, date_from=first, date_through=last)
        return snapshot, report


def _render_analytics_report(report: dict[str, object], *, view: str) -> None:
    scope = report["scope"]
    title = Text(f"PulseCLI analytics{_ui_separator()}{view}{_ui_separator()}{report['semester']['name']}")
    if scope.get("date_from") and scope.get("date_through"):
        title.append(f"{_ui_separator()}{scope['date_from']} to {scope['date_through']}")
    narrow = console.width < 120
    table = None
    if narrow:
        console.print(Text(str(title), style="bold bright_cyan"))
    else:
        table = Table(title=title, header_style="bold bright_cyan", border_style="bright_black")
        for heading in ("Scope", "Attended", "Skipped", "Completed", "Attendance", "Targets", "Review"):
            table.add_column(heading, justify="right" if heading in {"Attended", "Skipped", "Completed", "Attendance"} else "left")

    def add_summary(label: str, summary: dict[str, object]) -> None:
        percentage = summary["attendance_percentage"]
        if percentage is None:
            target_label = "NO DATA"
        else:
            primary = f"{summary['primary_target_percent']}% {'met' if summary['primary_target_met'] else 'below'}"
            secondary = f"{summary['secondary_target_percent']}% {'met' if summary['secondary_target_met'] else 'below'}"
            target_label = f"{primary}{_ui_separator()}{secondary}"
        attendance_label = f"{percentage:.2f}%" if percentage is not None else "NO DATA"
        if narrow:
            _compact_card(
                label,
                [("Attended", summary["attended"]), ("Skipped", summary["skipped"]),
                 ("Completed", summary["completed"]), ("Attendance", attendance_label),
                 ("Targets", target_label), ("Review", summary["state"])],
                title_style="bold",
            )
        else:
            assert table is not None
            table.add_row(
                Text(label), str(summary["attended"]), str(summary["skipped"]),
                str(summary["completed"]), attendance_label, target_label, str(summary["state"]),
            )

    attendance = report["attendance"]
    add_summary("Overall", attendance["overall"])
    if scope.get("kind") is None:
        add_summary("Class", attendance["by_kind"]["class"])
        add_summary("Lab", attendance["by_kind"]["lab"])
    for subject in attendance["subjects"]:
        add_summary(str(subject["subject_name"]), subject["overall"])
    if table is not None:
        console.print(table)

    study = report["study"]
    if study["available"]:
        study_title = "Study activity - semester calendar window only (not verified semester membership)"
        measures = (
            ("All trusted study activity", "sessions", "duration_seconds"),
            ("Timer-measured", "timer_sessions", "timer_duration_seconds"),
            ("Manual estimate", "manual_estimate_sessions", "manual_estimate_duration_seconds"),
            ("Legacy / unknown provenance", "legacy_or_unknown_sessions", "legacy_or_unknown_duration_seconds"),
        )
        if narrow:
            console.print(Text(study_title, style="bold bright_cyan"))
            for label, sessions_key, duration_key in measures:
                _compact_card(label, [("Sessions", study["summary"][sessions_key]),
                                      ("Duration", format_duration(int(study["summary"][duration_key])))],
                              title_style="bold")
        else:
            study_table = Table(title=Text(study_title), header_style="bold bright_cyan", border_style="bright_black")
            study_table.add_column("Measure")
            study_table.add_column("Sessions", justify="right")
            study_table.add_column("Duration", justify="right")
            for label, sessions_key, duration_key in measures:
                study_table.add_row(label, str(study["summary"][sessions_key]),
                                    format_duration(int(study["summary"][duration_key])))
            console.print(study_table)
    else:
        console.print(Text(str(study["unavailable_reason"]), style="yellow"))

    if view in {"weekly", "monthly"}:
        grain = view
        if narrow:
            console.print(Text(f"{view.title()} history", style="bold bright_cyan"))
            buckets = report["trends"][grain]
            if not buckets:
                console.print(Text("No period observations for this range.", style="dim"))
            for bucket in buckets:
                observation = str(bucket.get("observation_status", "complete")).replace("_", " ").title()
                if bucket.get("incomplete_observation"):
                    observation += f"{_ui_separator()}incomplete"
                _compact_card(
                    str(bucket["key"]),
                    [("Attended", bucket["attended"]), ("Skipped", bucket["skipped"]),
                     ("Study time", format_duration(int(bucket["study_seconds"]))),
                     ("Range clipped", "Yes" if bucket["partial"] else "No"),
                     ("Observation", observation)],
                    title_style="bold",
                )
        else:
            period_table = Table(title=Text(f"{view.title()} history"), header_style="bold bright_cyan", border_style="bright_black")
            period_table.add_column("Period")
            period_table.add_column("Attended", justify="right")
            period_table.add_column("Skipped", justify="right")
            period_table.add_column("Study time", justify="right")
            period_table.add_column("Range clipped")
            period_table.add_column("Observation")
            for bucket in report["trends"][grain]:
                observation = str(bucket.get("observation_status", "complete")).replace("_", " ").title()
                if bucket.get("incomplete_observation"):
                    observation += f"{_ui_separator()}incomplete"
                period_table.add_row(
                    str(bucket["key"]), str(bucket["attended"]), str(bucket["skipped"]),
                    format_duration(int(bucket["study_seconds"])), "Yes" if bucket["partial"] else "No",
                    observation,
                )
            console.print(period_table)

    quality = report["data_quality"]
    if quality["state"] == "DATA REVIEW":
        console.print(Text(f"DATA REVIEW{_ui_separator()}some relevant records or timetable coverage require review; only trusted records contribute to totals.", style="yellow"))
        for key, label in (("attendance_excluded_records", "Attendance"), ("study_excluded_records", "Study")):
            records = quality.get(key, [])
            if records:
                ids = ", ".join(f"#{item['record_id']}" for item in records)
                console.print(Text(f"{label} excluded record IDs: {ids}", style="yellow"))
        for key, label in (("past_scheduled_without_outcome_ids", "Past scheduled sessions without outcomes"),
                           ("active_duplicate_occurrence_ids", "Active ambiguous occurrences")):
            ids = report["schedule_quality"].get(key, [])
            if ids:
                console.print(Text(f"{label}: " + ", ".join(f"#{item}" for item in ids), style="yellow"))
    elif quality["state"] == "NO DATA":
        console.print(Text(f"NO DATA{_ui_separator()}no trusted attendance or dated study activity in this scope.", style="yellow"))
    else:
        console.print(Text("Data quality: OK", style="green"))


def _analytics_command(
    ctx: typer.Context, *, view: str, semester_name: str, subject_name: str | None,
    kind: str | None, date_from_text: str | None, date_through_text: str | None,
) -> None:
    try:
        _, report = _analytics_material(
            ctx, semester_name=semester_name, subject_name=subject_name, kind=kind,
            date_from_text=date_from_text, date_through_text=date_through_text,
        )
        _render_analytics_report(report, view=view)
    except ValueError as exc:
        _print_error(str(exc))
        raise typer.Exit(code=1) from exc


@analytics_app.command("semester")
def analytics_semester(
    ctx: typer.Context,
    semester: str = typer.Argument(..., help="Semester name; historical attendance uses stored semester snapshots."),
    kind: str | None = typer.Option(None, "--kind", help="Optional attendance category: class or lab."),
    date_from: str | None = typer.Option(None, "--from", help="Inclusive canonical YYYY-MM-DD start date."),
    date_through: str | None = typer.Option(None, "--through", help="Inclusive canonical YYYY-MM-DD end date."),
) -> None:
    """Show semester attendance, study activity and data-quality analytics."""
    _analytics_command(ctx, view="semester", semester_name=semester, subject_name=None, kind=kind,
                       date_from_text=date_from, date_through_text=date_through)


@analytics_app.command("subject")
def analytics_subject(
    ctx: typer.Context,
    subject: str = typer.Argument(..., help="Subject name."),
    semester: str = typer.Option(..., "--semester", help="Historical semester scope."),
    kind: str | None = typer.Option(None, "--kind", help="Optional attendance category: class or lab."),
    date_from: str | None = typer.Option(None, "--from", help="Inclusive canonical YYYY-MM-DD start date."),
    date_through: str | None = typer.Option(None, "--through", help="Inclusive canonical YYYY-MM-DD end date."),
) -> None:
    """Show subject attendance in its stored semester context."""
    _analytics_command(ctx, view="subject", semester_name=semester, subject_name=subject, kind=kind,
                       date_from_text=date_from, date_through_text=date_through)


@analytics_app.command("weekly")
def analytics_weekly(
    ctx: typer.Context,
    semester: str = typer.Option(..., "--semester", help="Semester name."),
    subject: str | None = typer.Option(None, "--subject", help="Optional attendance subject filter."),
    kind: str | None = typer.Option(None, "--kind", help="Optional attendance category: class or lab."),
    date_from: str | None = typer.Option(None, "--from", help="Inclusive canonical YYYY-MM-DD start date."),
    date_through: str | None = typer.Option(None, "--through", help="Inclusive canonical YYYY-MM-DD end date."),
) -> None:
    """Show ISO Monday-to-Sunday attendance and study trends."""
    _analytics_command(ctx, view="weekly", semester_name=semester, subject_name=subject, kind=kind,
                       date_from_text=date_from, date_through_text=date_through)


@analytics_app.command("monthly")
def analytics_monthly(
    ctx: typer.Context,
    semester: str = typer.Option(..., "--semester", help="Semester name."),
    subject: str | None = typer.Option(None, "--subject", help="Optional attendance subject filter."),
    kind: str | None = typer.Option(None, "--kind", help="Optional attendance category: class or lab."),
    date_from: str | None = typer.Option(None, "--from", help="Inclusive canonical YYYY-MM-DD start date."),
    date_through: str | None = typer.Option(None, "--through", help="Inclusive canonical YYYY-MM-DD end date."),
) -> None:
    """Show calendar-month attendance and study trends."""
    _analytics_command(ctx, view="monthly", semester_name=semester, subject_name=subject, kind=kind,
                       date_from_text=date_from, date_through_text=date_through)


def _export_command(
    ctx: typer.Context, path: Path, *, output_format: str, semester: str, subject: str | None,
    kind: str | None, date_from: str | None, date_through: str | None,
    include_notes: bool, overwrite: bool,
) -> None:
    try:
        snapshot, report = _analytics_material(
            ctx, semester_name=semester, subject_name=subject, kind=kind,
            date_from_text=date_from, date_through_text=date_through,
        )
        payload = (build_csv_bundle(snapshot, report, include_notes=include_notes)
                   if output_format == "csv" else serialize_json_export(snapshot, report, include_notes=include_notes))
        result = publish_bytes_atomically(payload, path, _db_path(ctx), overwrite=overwrite)
        console.print(Text(f"{output_format.upper()} analytics export created atomically: {result}", style="green"))
    except (ValueError, PulseDatabaseError, OSError, zipfile.BadZipFile) as exc:
        _print_error(str(exc))
        raise typer.Exit(code=2) from exc


@export_app.command("csv")
def export_csv(
    ctx: typer.Context,
    path: Path = typer.Argument(..., help="ZIP bundle destination containing manifest.json and CSV files."),
    semester: str = typer.Option(..., "--semester", help="Semester name."),
    subject: str | None = typer.Option(None, "--subject", help="Optional attendance subject filter."),
    kind: str | None = typer.Option(None, "--kind", help="Optional attendance category: class or lab."),
    date_from: str | None = typer.Option(None, "--from", help="Inclusive canonical YYYY-MM-DD start date."),
    date_through: str | None = typer.Option(None, "--through", help="Inclusive canonical YYYY-MM-DD end date."),
    include_notes: bool = typer.Option(False, "--include-notes", help="Include free-text attendance and schedule notes."),
    overwrite: bool = typer.Option(False, "--overwrite", help="Replace an existing export only after successful serialization."),
) -> None:
    """Export a versioned ZIP bundle of CSV files and a manifest."""
    _export_command(ctx, path, output_format="csv", semester=semester, subject=subject, kind=kind,
                    date_from=date_from, date_through=date_through, include_notes=include_notes, overwrite=overwrite)


@export_app.command("json")
def export_json(
    ctx: typer.Context,
    path: Path = typer.Argument(..., help="JSON export destination."),
    semester: str = typer.Option(..., "--semester", help="Semester name."),
    subject: str | None = typer.Option(None, "--subject", help="Optional attendance subject filter."),
    kind: str | None = typer.Option(None, "--kind", help="Optional attendance category: class or lab."),
    date_from: str | None = typer.Option(None, "--from", help="Inclusive canonical YYYY-MM-DD start date."),
    date_through: str | None = typer.Option(None, "--through", help="Inclusive canonical YYYY-MM-DD end date."),
    include_notes: bool = typer.Option(False, "--include-notes", help="Include free-text attendance and schedule notes."),
    overwrite: bool = typer.Option(False, "--overwrite", help="Replace an existing export only after successful serialization."),
) -> None:
    """Export the versioned analytics JSON interchange format (not a DB backup)."""
    _export_command(ctx, path, output_format="json", semester=semester, subject=subject, kind=kind,
                    date_from=date_from, date_through=date_through, include_notes=include_notes, overwrite=overwrite)


def _render_portable_inspection(result: dict[str, object], label: str) -> None:
    console.print(Text(f"Portable backup {label}: valid", style="green"))
    console.print(Text(f"Source schema: {result['source_schema_version']}{_ui_separator()}Resulting supported schema: {result['resulting_schema_version']}{_ui_separator()}Migration required: {'yes' if result['migration_required'] else 'no'}"))
    console.print(Text(f"Database size: {result['database_size_bytes']} bytes{_ui_separator()}SHA-256: {result['database_sha256']}"))
    table = Table(title=Text("Actual source snapshot table counts"), header_style="bold bright_cyan", border_style="bright_black")
    table.add_column("Table")
    table.add_column("Rows", justify="right")
    for name, count in result["table_counts"].items():
        table.add_row(Text(str(name)), str(count))
    console.print(table)
    if result["migration_required"]:
        migrated = Table(title=Text("Table counts after staged compatibility migration"), header_style="bold bright_cyan", border_style="bright_black")
        migrated.add_column("Table")
        migrated.add_column("Rows", justify="right")
        for name, count in result["resulting_table_counts"].items():
            migrated.add_row(Text(str(name)), str(count))
        console.print(migrated)
    if not result.get("source_attendance_quality_available", True):
        console.print(Text(
            "Source-schema attendance quality is unavailable: this historical schema predates the schema-v5 identity-conflict field. "
            "The data-quality counts below come from the staged compatibility preview after supported migration.",
            style="yellow",
        ))
    quality = result["resulting_data_quality_counts"]
    if quality:
        title = (
            "Staged compatibility-preview data-quality counts"
            if result.get("migration_required")
            else "Validated database data-quality counts"
        )
        qtable = Table(title=title, header_style="bold bright_cyan", border_style="bright_black")
        qtable.add_column("Condition")
        qtable.add_column("Records", justify="right")
        for name, count in quality.items():
            qtable.add_row(Text(str(name)), str(count))
        console.print(qtable)
    console.print(Text("Manifest values are claims; the database was staged and validated independently. SHA-256 is not a digital signature. Package contents are unencrypted.", style="dim"))


@portable_backup_app.command("create")
def portable_backup_create(
    ctx: typer.Context,
    path: Path = typer.Argument(..., help="New .pulsebackup package path."),
    overwrite: bool = typer.Option(False, "--overwrite", help="Replace an existing package only after verification."),
) -> None:
    """Create a portable backup using the existing SQLite backup/recovery engine."""
    try:
        result = create_portable_backup(_db_path(ctx), path, overwrite=overwrite)
        console.print(Text(f"Verified portable backup created: {result}", style="green"))
    except (ValueError, PulseDatabaseError, OSError, zipfile.BadZipFile) as exc:
        _print_error(str(exc))
        raise typer.Exit(code=2) from exc


def _portable_inspect_command(path: Path, *, details: bool = False) -> None:
    try:
        result = inspect_portable_backup(path, include_record_details=details)
        _render_portable_inspection(result, "inspection")
    except (ValueError, PulseDatabaseError, OSError, zipfile.BadZipFile) as exc:
        _print_error(str(exc))
        raise typer.Exit(code=2) from exc


@portable_backup_app.command("inspect")
def portable_backup_inspect(
    path: Path = typer.Argument(..., help="Existing .pulsebackup package."),
    details: bool = typer.Option(False, "--details", help="Include stable record-level data-quality IDs; does not expose personal text."),
) -> None:
    """Inspect a portable backup and verify its staged database."""
    _portable_inspect_command(path, details=details)


@portable_backup_app.command("restore-preview")
def portable_backup_restore_preview(
    path: Path = typer.Argument(..., help="Existing .pulsebackup package."),
    details: bool = typer.Option(False, "--details", help="Include stable record-level data-quality IDs; does not expose personal text."),
) -> None:
    """Preview compatibility and staged migration without touching the active database."""
    _portable_inspect_command(path, details=details)


@portable_backup_app.command("restore")
def portable_backup_restore(
    ctx: typer.Context,
    path: Path = typer.Argument(..., help="Existing .pulsebackup package."),
    confirm: bool = typer.Option(False, "--confirm", help="Confirm replacing/creating the destination database."),
) -> None:
    """Revalidate a portable package and restore through the existing SQLite recovery API."""
    try:
        restored, safety_copy, details = restore_portable_backup(
            path, _db_path(ctx), confirm=confirm, keep_current=True
        )
        console.print(Text(f"Portable database restored and validated: {restored}", style="green"))
        console.print(Text(f"Resulting schema version: {details['resulting_schema_version']}"))
        if safety_copy is not None:
            console.print(Text(f"Pre-restore safety copy: {safety_copy}", style="cyan"))
    except (ValueError, PulseDatabaseError, OSError, zipfile.BadZipFile) as exc:
        _print_error(str(exc))
        raise typer.Exit(code=2) from exc


if __name__ == "__main__":
    app()
