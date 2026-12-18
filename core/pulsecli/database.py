"""SQLite connections, atomic schema migrations, and validated local recovery."""
from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import tempfile
import uuid
import time
import threading
from functools import lru_cache
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator

from pulsecli.normalization import normalize_name
from pulsecli.study_validation import measured_study_row_valid
from pulsecli.attendance_dates import parse_canonical_attendance_date

DEFAULT_DB_PATH = Path.home() / ".pulsecli" / "pulse.db"
LATEST_SCHEMA_VERSION = 5
MIGRATION_NAMES = {
    1: "initial_schema",
    2: "academic_record_integrity",
    3: "record_identity_and_validation",
    4: "timetable_and_attendance_forecasting",
    5: "forecast_integrity_and_scope_coverage",
}


_LOCK_TIMEOUT_SECONDS = 5.0
_LOCAL_LOCKS: dict[str, threading.Lock] = {}
_LOCAL_LOCKS_GUARD = threading.Lock()
_LOCK_LOCAL_STATE = threading.local()


def _assert_single_link_database_file(path: Path, role: str = "Database file") -> None:
    """Reject hard-linked database files whose aliases evade path locks."""
    try:
        metadata = path.stat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PulseDatabaseError(f"Cannot inspect {role.lower()} '{path}': {exc}") from exc
    if not stat.S_ISREG(metadata.st_mode):
        return
    if int(metadata.st_nlink) > 1:
        raise PulseDatabaseError(
            f"{role} '{path}' has {metadata.st_nlink} hard links. PulseCLI coordinates by canonical path, "
            "not inode; use a single-link local database file and remove the extra hard-link alias before retrying."
        )


def _assert_safe_database_destination(path: Path) -> None:
    """Refuse paths reserved for PulseCLI locks or SQLite sidecars."""
    name = path.name.casefold()
    reserved_suffixes = (".pulsecli.lock", "-wal", "-shm", "-journal")
    matched = next((suffix for suffix in reserved_suffixes if name.endswith(suffix)), None)
    if matched is not None:
        raise PulseDatabaseError(
            f"Refusing reserved destination '{path}': names ending in {matched!r} are used by "
            "PulseCLI locking or SQLite recovery. Choose a separate .db or .sqlite3 filename."
        )


@contextmanager
def _database_operation_lock(path: Path | str):
    """Crash-released, bounded, reentrant per-path interprocess coordination."""
    resolved = str(Path(path).expanduser().resolve())
    held = getattr(_LOCK_LOCAL_STATE, "held", None)
    if held is None:
        held = {}
        _LOCK_LOCAL_STATE.held = held
    if resolved in held:
        held[resolved] += 1
        try:
            yield
        finally:
            held[resolved] -= 1
        return

    with _LOCAL_LOCKS_GUARD:
        local_lock = _LOCAL_LOCKS.setdefault(resolved, threading.Lock())
    if not local_lock.acquire(timeout=_LOCK_TIMEOUT_SECONDS):
        raise PulseDatabaseError("Database is busy in another PulseCLI operation; retry shortly.")
    handle = None
    locked = False
    try:
        lock_path = Path(resolved + ".pulsecli.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(lock_path, "a+b")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except (BlockingIOError, OSError):
                if time.monotonic() >= deadline:
                    raise PulseDatabaseError("Database is busy in another PulseCLI process; retry shortly.")
                time.sleep(0.05)
        held[resolved] = 1
        try:
            yield
        finally:
            held.pop(resolved, None)
    except OSError as exc:
        raise PulseDatabaseError(f"Cannot coordinate access to database '{resolved}': {exc}") from exc
    finally:
        try:
            if locked and handle is not None:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            if handle is not None:
                handle.close()
            local_lock.release()


@contextmanager
def _database_operation_locks(paths: list[Path | str]):
    """Acquire multiple path locks in canonical order with bounded waits."""
    canonical = sorted({str(Path(p).expanduser().resolve()) for p in paths})
    held = getattr(_LOCK_LOCAL_STATE, "held", {}) or {}
    already = set(held)
    new = [p for p in canonical if p not in already]
    if already and new and min(new) < max(already):
        raise PulseDatabaseError(
            "Cannot acquire database paths out of canonical lock order; retry from an outer operation."
        )
    with ExitStack() as stack:
        for item in canonical:
            stack.enter_context(_database_operation_lock(Path(item)))
        yield


@contextmanager
def _publication_operation_locks(source_database: Path | str, destination: Path | str):
    """Coordinate a file publication with both its source DB and destination path.

    Destination locks use the same canonical path lock files as database opens,
    backups and restores. A live connection in this thread is never replaced.
    """
    source = resolve_db_path(source_database)
    if str(source) == ":memory:":
        raise PulseDatabaseError("File publication requires a persistent source database path.")
    requested = Path(destination).expanduser()
    if requested.is_symlink():
        raise PulseDatabaseError("Refusing a symbolic-link publication destination; choose a direct file path.")
    target = requested.resolve()
    held = getattr(_LOCK_LOCAL_STATE, "held", {}) or {}
    if str(target) in held:
        raise PulseDatabaseError(
            "Cannot publish over a destination while this thread already holds its live database connection."
        )
    with _database_operation_locks([source.resolve(), target]):
        yield target


def _assert_not_sqlite_database_destination(path: Path) -> None:
    """Protect recognizable SQLite databases regardless of their filename.

    Common database suffixes are additionally treated conservatively for
    damaged/truncated database-like files whose complete header is unavailable.
    """
    if not path.exists() or not path.is_file():
        return
    sqlite_prefix = b"SQLite format 3"
    try:
        with path.open("rb") as handle:
            header = handle.read(100)
    except OSError as exc:
        raise PulseDatabaseError(f"Cannot inspect publication destination '{path}': {exc}") from exc
    is_sqlite = header.startswith(sqlite_prefix) or (bool(header) and sqlite_prefix.startswith(header))
    database_suffix = path.suffix.casefold() in {".db", ".sqlite", ".sqlite3", ".db3", ".s3db"}
    if is_sqlite or database_suffix:
        raise PulseDatabaseError(
            f"Refusing to replace '{path}': it is a recognizable SQLite database or database-like file. "
            "Use the dedicated database backup/restore commands instead of an analytics or portable export destination."
        )


def _same_filesystem_path(left: Path, right: Path) -> bool:
    """Detect aliases via resolved paths and samefile when both exist."""
    if left.resolve() == right.resolve():
        return True
    try:
        return left.exists() and right.exists() and os.path.samefile(left, right)
    except OSError:
        return False


def _assert_no_sqlite_sidecars(path: Path) -> None:
    sidecars = [Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    present = [str(item) for item in sidecars if item.exists()]
    if present:
        raise PulseDatabaseError(
            "Refusing replacement without exclusive access: SQLite sidecars are present: " + ", ".join(present)
        )


class PulseDatabaseError(RuntimeError):
    """A database, migration, backup, or restore operation failed."""


def resolve_db_path(path: Path | str | None = None) -> Path:
    if path is not None:
        return Path(path).expanduser()
    env_path = os.getenv("PULSECLI_DB")
    return Path(env_path).expanduser() if env_path else DEFAULT_DB_PATH


def _table_names(connection: sqlite3.Connection) -> set[str]:
    return {str(row[0]) for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )}


def _column_rows(connection: sqlite3.Connection, table: str) -> list[sqlite3.Row]:
    return connection.execute(f'PRAGMA table_info("{table}")').fetchall()


def _column_names(connection: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in _column_rows(connection, table)}


def _table_sql(connection: sqlite3.Connection, table: str) -> str:
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return str(row[0] or "").lower() if row else ""


def _index_columns(connection: sqlite3.Connection, index_name: str) -> list[str]:
    return [str(r[2]) for r in connection.execute(f'PRAGMA index_info("{index_name}")')]


def _has_unique_columns(connection: sqlite3.Connection, table: str, columns: tuple[str, ...]) -> bool:
    for row in connection.execute(f'PRAGMA index_list("{table}")'):
        if int(row[2]) and tuple(_index_columns(connection, str(row[1]))) == columns:
            return True
    return False


def _has_index(connection: sqlite3.Connection, name: str, columns: tuple[str, ...] | None = None) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (name,)
    ).fetchone()
    return bool(row) and (columns is None or tuple(_index_columns(connection, name)) == columns)


def _column_type(connection: sqlite3.Connection, table: str, column: str) -> str | None:
    for row in _column_rows(connection, table):
        if str(row[1]) == column:
            return str(row[2]).upper()
    return None


def _has_primary_key(connection: sqlite3.Connection, table: str, column: str) -> bool:
    return any(str(row[1]) == column and int(row[5]) > 0 for row in _column_rows(connection, table))


def _column_is_required(connection: sqlite3.Connection, table: str, column: str) -> bool:
    return any(str(row[1]) == column and bool(row[3]) for row in _column_rows(connection, table))


def _index_sql(connection: sqlite3.Connection, index_name: str) -> str:
    row = connection.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (index_name,)).fetchone()
    return " ".join(str(row[0] or "").lower().split()) if row else ""


def _table_sql_compact(connection: sqlite3.Connection, table: str) -> str:
    return " ".join(_table_sql(connection, table).split())


def _index_is_unique_partial(connection: sqlite3.Connection, table: str, name: str, columns: tuple[str, ...]) -> bool:
    for row in connection.execute(f'PRAGMA index_list("{table}")'):
        if str(row[1]) == name:
            return bool(row[2]) and bool(row[4]) and tuple(_index_columns(connection, name)) == columns
    return False


def _foreign_key_matches(connection: sqlite3.Connection, table: str, ref_table: str, from_col: str, to_col: str, on_delete: str) -> bool:
    return any(
        str(row[2]) == ref_table and str(row[3]) == from_col and str(row[4]) == to_col
        and str(row[6]).upper() == on_delete.upper()
        for row in connection.execute(f'PRAGMA foreign_key_list("{table}")')
    )


def _migration_1(connection: sqlite3.Connection) -> None:
    """Create the original v1 schema for a new PulseCLI database."""
    statements = [
        """CREATE TABLE IF NOT EXISTS subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('class', 'lab')),
            status TEXT NOT NULL CHECK (status IN ('attended', 'skipped')),
            occurred_on TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS study_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            topic TEXT NOT NULL COLLATE NOCASE,
            duration_seconds INTEGER NOT NULL CHECK (duration_seconds > 0),
            started_at TEXT NOT NULL,
            ended_at TEXT NOT NULL,
            session_date TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        "CREATE INDEX IF NOT EXISTS idx_attendance_subject_date ON attendance(subject_id, occurred_on)",
        "CREATE INDEX IF NOT EXISTS idx_study_date ON study_sessions(session_date)",
        "CREATE INDEX IF NOT EXISTS idx_study_topic ON study_sessions(topic)",
    ]
    for statement in statements:
        connection.execute(statement)


def _migration_2(connection: sqlite3.Connection) -> None:
    """Add academic organization, configurable targets, and integrity metadata."""
    connection.execute(
        """CREATE TABLE IF NOT EXISTS semesters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            starts_on TEXT,
            ends_on TEXT,
            is_current INTEGER NOT NULL DEFAULT 0 CHECK (is_current IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (starts_on IS NULL OR ends_on IS NULL OR starts_on <= ends_on)
        )"""
    )

    subject_columns = _column_names(connection, "subjects")
    if "code" not in subject_columns:
        connection.execute("ALTER TABLE subjects ADD COLUMN code TEXT")
    if "semester_id" not in subject_columns:
        connection.execute(
            "ALTER TABLE subjects ADD COLUMN semester_id INTEGER REFERENCES semesters(id) ON DELETE SET NULL"
        )

    attendance_columns = _column_names(connection, "attendance")
    if "semester_id" not in attendance_columns:
        connection.execute(
            "ALTER TABLE attendance ADD COLUMN semester_id INTEGER REFERENCES semesters(id) ON DELETE SET NULL"
        )

    connection.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_subjects_code_unique
           ON subjects(code COLLATE NOCASE)
           WHERE code IS NOT NULL AND TRIM(code) <> ''"""
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_subjects_semester ON subjects(semester_id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_attendance_semester ON attendance(semester_id, occurred_on)"
    )
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_semesters_one_current ON semesters(is_current) WHERE is_current = 1"
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS app_settings (
            setting_key TEXT PRIMARY KEY,
            setting_value TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    connection.execute(
        "INSERT OR IGNORE INTO app_settings(setting_key, setting_value) VALUES ('attendance_primary_target', '85')"
    )
    connection.execute(
        "INSERT OR IGNORE INTO app_settings(setting_key, setting_value) VALUES ('attendance_secondary_target', '75')"
    )


def _migration_3(connection: sqlite3.Connection) -> None:
    """Add explicit session identity, Unicode keys, and strict new study rows."""
    connection.execute("ALTER TABLE attendance ADD COLUMN session_number INTEGER CHECK (session_number IS NULL OR (typeof(session_number)='integer' AND session_number >= 1))")
    connection.execute("CREATE UNIQUE INDEX idx_attendance_session_unique ON attendance(subject_id, occurred_on, kind, session_number) WHERE session_number IS NOT NULL")

    connection.execute("ALTER TABLE subjects ADD COLUMN name_key TEXT NOT NULL DEFAULT ''")
    for row in connection.execute("SELECT id,name FROM subjects").fetchall():
        connection.execute("UPDATE subjects SET name_key=? WHERE id=?", (normalize_name(str(row['name'])), row['id']))
    connection.execute("CREATE INDEX idx_subjects_name_key ON subjects(name_key)")

    # The released v2 app_settings TEXT PRIMARY KEY relied on SQLite's legacy
    # nullable-PK behavior. Rebuild in v3 to enforce explicit NOT NULL.
    connection.execute("ALTER TABLE app_settings RENAME TO app_settings_v2")
    connection.execute("""CREATE TABLE app_settings (
        setting_key TEXT PRIMARY KEY NOT NULL,
        setting_value TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    connection.execute("INSERT INTO app_settings(setting_key,setting_value,updated_at) SELECT setting_key,setting_value,updated_at FROM app_settings_v2")
    connection.execute("DROP TABLE app_settings_v2")

    # Rebuild study_sessions so manual entries do not pretend to have measured
    # clock times and new rows receive database-enforced value constraints.
    sequence_row = connection.execute(
        "SELECT seq FROM sqlite_sequence WHERE name='study_sessions'"
    ).fetchone()
    prior_sequence = int(sequence_row[0]) if sequence_row else 0
    connection.execute("DROP INDEX IF EXISTS idx_study_date")
    connection.execute("DROP INDEX IF EXISTS idx_study_topic")
    connection.execute("ALTER TABLE study_sessions RENAME TO study_sessions_v2")
    connection.execute("""CREATE TABLE study_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        topic TEXT NOT NULL,
        topic_key TEXT NOT NULL,
        duration_seconds INTEGER NOT NULL,
        started_at TEXT,
        ended_at TEXT,
        session_date TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        entry_method TEXT NOT NULL CHECK (entry_method IN ('timer','manual','legacy')),
        CHECK (entry_method='legacy' OR (
            length(trim(topic)) > 0
            AND typeof(duration_seconds)='integer'
            AND duration_seconds BETWEEN 1 AND 86400
            AND ((entry_method='manual' AND started_at IS NULL AND ended_at IS NULL)
              OR (entry_method='timer' AND started_at IS NOT NULL AND ended_at IS NOT NULL
                  AND julianday(started_at) IS NOT NULL AND julianday(ended_at) IS NOT NULL
                  AND julianday(ended_at) >= julianday(started_at)))
        ))
    )""")
    legacy_rows = connection.execute(
        "SELECT id,topic,duration_seconds,started_at,ended_at,session_date,created_at FROM study_sessions_v2"
    ).fetchall()
    for row in legacy_rows:
        topic = str(row['topic'])
        connection.execute(
            """INSERT INTO study_sessions
               (id,topic,topic_key,duration_seconds,started_at,ended_at,session_date,created_at,entry_method)
               VALUES (?,?,?,?,?,?,?,?, 'legacy')""",
            (row['id'], topic, normalize_name(topic), row['duration_seconds'], row['started_at'],
             row['ended_at'], row['session_date'], row['created_at']),
        )
    connection.execute("DROP TABLE study_sessions_v2")
    current_max = connection.execute("SELECT COALESCE(MAX(id),0) FROM study_sessions").fetchone()[0]
    new_sequence = max(prior_sequence, int(current_max or 0))
    connection.execute("DELETE FROM sqlite_sequence WHERE name='study_sessions'")
    connection.execute("INSERT INTO sqlite_sequence(name,seq) VALUES ('study_sessions',?)", (new_sequence,))
    connection.execute("CREATE INDEX idx_study_date ON study_sessions(session_date)")
    connection.execute("CREATE INDEX idx_study_topic_key ON study_sessions(topic_key)")



def _migration_4(connection: sqlite3.Connection) -> None:
    """Add offline timetable occurrences and explicit attendance links."""
    connection.execute("""CREATE TABLE timetable_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        semester_id INTEGER NOT NULL REFERENCES semesters(id) ON DELETE RESTRICT,
        subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE RESTRICT,
        weekday INTEGER NOT NULL CHECK (typeof(weekday)='integer' AND weekday BETWEEN 1 AND 7),
        starts_at TEXT NOT NULL,
        ends_at TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('class','lab')),
        active_from TEXT NOT NULL,
        active_through TEXT NOT NULL,
        room TEXT,
        note TEXT,
        is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (typeof(is_enabled)='integer' AND is_enabled IN (0,1)),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CHECK (starts_at < ends_at),
        CHECK (active_from <= active_through)
    )""")
    connection.execute("""CREATE TABLE timetable_holidays (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        semester_id INTEGER NOT NULL REFERENCES semesters(id) ON DELETE RESTRICT,
        holiday_on TEXT NOT NULL,
        label TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (semester_id, holiday_on)
    )""")
    connection.execute("""CREATE TABLE scheduled_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        rule_id INTEGER REFERENCES timetable_rules(id) ON DELETE RESTRICT,
        recurrence_date TEXT,
        semester_id INTEGER NOT NULL REFERENCES semesters(id) ON DELETE RESTRICT,
        subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE RESTRICT,
        kind TEXT NOT NULL CHECK (kind IN ('class','lab')),
        scheduled_on TEXT NOT NULL,
        starts_at TEXT NOT NULL,
        ends_at TEXT NOT NULL,
        room TEXT,
        note TEXT,
        origin TEXT NOT NULL CHECK (origin IN ('recurring','additional','rescheduled')),
        status TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled','cancelled')),
        replaces_session_id INTEGER UNIQUE REFERENCES scheduled_sessions(id) ON DELETE RESTRICT,
        cancellation_reason TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CHECK (starts_at < ends_at),
        CHECK (
            (origin='recurring' AND rule_id IS NOT NULL AND recurrence_date IS NOT NULL AND replaces_session_id IS NULL)
            OR (origin='additional' AND rule_id IS NULL AND recurrence_date IS NULL AND replaces_session_id IS NULL)
            OR (origin='rescheduled' AND rule_id IS NULL AND recurrence_date IS NULL AND replaces_session_id IS NOT NULL)
        ),
        CHECK (
            (status='scheduled' AND cancellation_reason IS NULL)
            OR (status='cancelled' AND cancellation_reason IS NOT NULL AND length(trim(cancellation_reason)) > 0)
        )
    )""")
    connection.execute("""CREATE TABLE timetable_generation (
        semester_id INTEGER PRIMARY KEY REFERENCES semesters(id) ON DELETE RESTRICT,
        covered_from TEXT NOT NULL,
        covered_through TEXT NOT NULL,
        rules_fingerprint TEXT NOT NULL,
        generated_at TEXT NOT NULL
    )""")
    # SQLite permits adding a nullable FK without rewriting historical rows.
    # Every existing attendance record receives NULL; no historical link is inferred.
    connection.execute(
        "ALTER TABLE attendance ADD COLUMN scheduled_session_id INTEGER REFERENCES scheduled_sessions(id) ON DELETE RESTRICT"
    )
    connection.execute("CREATE UNIQUE INDEX idx_timetable_rules_natural ON timetable_rules(semester_id,subject_id,weekday,starts_at,ends_at,kind)")
    connection.execute("CREATE INDEX idx_timetable_rules_semester_weekday ON timetable_rules(semester_id,weekday,is_enabled)")
    connection.execute("CREATE INDEX idx_timetable_rules_subject_semester ON timetable_rules(subject_id,semester_id)")
    connection.execute("CREATE INDEX idx_timetable_holidays_semester_date ON timetable_holidays(semester_id,holiday_on)")
    connection.execute("CREATE UNIQUE INDEX idx_scheduled_sessions_recurrence ON scheduled_sessions(rule_id,recurrence_date) WHERE rule_id IS NOT NULL")
    connection.execute("CREATE INDEX idx_scheduled_sessions_semester_date_status ON scheduled_sessions(semester_id,scheduled_on,status)")
    connection.execute("CREATE INDEX idx_scheduled_sessions_subject_kind_date ON scheduled_sessions(subject_id,kind,scheduled_on)")
    connection.execute("CREATE INDEX idx_scheduled_sessions_rule_id ON scheduled_sessions(rule_id)")
    connection.execute("CREATE UNIQUE INDEX idx_attendance_scheduled_session_unique ON attendance(scheduled_session_id) WHERE scheduled_session_id IS NOT NULL")


def _migration_5(connection: sqlite3.Connection) -> None:
    """Quarantine pre-existing duplicate active occurrences and scope coverage metadata."""
    import json
    from pulsecli.timetable_validation import rules_fingerprint, rules_snapshot_json

    # Existing v4 databases may contain indistinguishable active sessions.
    # Preserve every row and ID; mark every candidate in each duplicate group.
    connection.execute(
        "ALTER TABLE scheduled_sessions ADD COLUMN identity_conflict INTEGER NOT NULL DEFAULT 0 "
        "CHECK (typeof(identity_conflict)='integer' AND identity_conflict IN (0,1))"
    )
    connection.execute("ALTER TABLE timetable_generation ADD COLUMN rules_snapshot TEXT")
    connection.execute("""UPDATE scheduled_sessions AS target SET identity_conflict=1
        WHERE status='scheduled' AND EXISTS (
            SELECT 1 FROM scheduled_sessions AS peer
            WHERE peer.status='scheduled'
              AND peer.semester_id=target.semester_id
              AND peer.subject_id=target.subject_id
              AND peer.kind=target.kind
              AND peer.scheduled_on=target.scheduled_on
              AND peer.starts_at=target.starts_at
              AND peer.ends_at=target.ends_at
              AND peer.id<>target.id
        )""")
    # A v4 generation snapshot can be reconstructed only when its full-rule
    # fingerprint still matches the rules now stored. Otherwise remain NULL
    # and require an explicit whole-semester regeneration.
    for row in connection.execute(
        "SELECT semester_id,rules_fingerprint FROM timetable_generation ORDER BY semester_id"
    ).fetchall():
        sid = int(row["semester_id"])
        current = rules_fingerprint(connection, sid)
        snapshot = rules_snapshot_json(connection, sid) if str(row["rules_fingerprint"]) == current else None
        connection.execute(
            "UPDATE timetable_generation SET rules_snapshot=? WHERE semester_id=?",
            (snapshot, sid),
        )
    connection.execute(
        "CREATE UNIQUE INDEX idx_scheduled_sessions_active_identity "
        "ON scheduled_sessions(semester_id,subject_id,kind,scheduled_on,starts_at,ends_at) "
        "WHERE status='scheduled' AND identity_conflict=0"
    )

def _validate_legacy_v1(connection: sqlite3.Connection) -> None:
    """Recognize the actual released 1.0 schema before treating it as PulseCLI."""
    required = {
        'subjects': {'id','name','created_at'},
        'attendance': {'id','subject_id','kind','status','occurred_on','note','created_at'},
        'study_sessions': {'id','topic','duration_seconds','started_at','ended_at','session_date','created_at'},
    }
    if not set(required).issubset(_table_names(connection)):
        raise PulseDatabaseError("Unversioned non-empty SQLite database does not match the PulseCLI 1.0 schema; no changes were made.")
    types = {
        'subjects': {'id':'INTEGER','name':'TEXT','created_at':'TEXT'},
        'attendance': {'id':'INTEGER','subject_id':'INTEGER','kind':'TEXT','status':'TEXT','occurred_on':'TEXT','note':'TEXT','created_at':'TEXT'},
        'study_sessions': {'id':'INTEGER','topic':'TEXT','duration_seconds':'INTEGER','started_at':'TEXT','ended_at':'TEXT','session_date':'TEXT','created_at':'TEXT'},
    }
    required_not_null = {
        'subjects': {'name','created_at'},
        'attendance': {'subject_id','kind','status','occurred_on','note','created_at'},
        'study_sessions': {'topic','duration_seconds','started_at','ended_at','session_date','created_at'},
    }
    for table, columns in required.items():
        if not columns.issubset(_column_names(connection, table)):
            raise PulseDatabaseError(f"Unversioned database {table} has missing columns; no changes were made.")
        if not _has_primary_key(connection, table, 'id'):
            raise PulseDatabaseError(f"Unversioned database {table} is missing its id primary key; no changes were made.")
        if 'autoincrement' not in _table_sql_compact(connection, table):
            raise PulseDatabaseError(f"Unversioned database {table} is missing the released AUTOINCREMENT identity; no changes were made.")
        for column, expected_type in types[table].items():
            if _column_type(connection, table, column) != expected_type:
                raise PulseDatabaseError(f"Unversioned database {table}.{column} must be {expected_type}; no changes were made.")
        for column in required_not_null[table]:
            if not _column_is_required(connection, table, column):
                raise PulseDatabaseError(f"Unversioned database {table}.{column} is missing NOT NULL; no changes were made.")
    if not _has_unique_columns(connection, 'subjects', ('name',)):
        raise PulseDatabaseError("Unversioned database subjects.name is missing its unique constraint; no changes were made.")
    if not _foreign_key_matches(connection, 'attendance', 'subjects', 'subject_id', 'id', 'CASCADE'):
        raise PulseDatabaseError("Unversioned database attendance is missing its subject foreign key with ON DELETE CASCADE.")
    attendance_sql = _table_sql_compact(connection, 'attendance')
    if "check (kind in ('class', 'lab'))" not in attendance_sql or "check (status in ('attended', 'skipped'))" not in attendance_sql:
        raise PulseDatabaseError("Unversioned database attendance lacks the released kind/status CHECK constraints.")
    if 'check (duration_seconds > 0)' not in _table_sql_compact(connection, 'study_sessions'):
        raise PulseDatabaseError("Unversioned database study_sessions lacks its positive-duration CHECK constraint.")
    for index_name, columns in (
        ('idx_attendance_subject_date', ('subject_id','occurred_on')),
        ('idx_study_date', ('session_date',)),
        ('idx_study_topic', ('topic',)),
    ):
        if not _has_index(connection, index_name, columns):
            raise PulseDatabaseError(f"Unversioned database is missing required index {index_name}.")
    if connection.execute('PRAGMA foreign_key_check').fetchall():
        raise PulseDatabaseError("Unversioned database contains foreign-key violations; no changes were made.")



def _canonical_sql(sql: str) -> str:
    """Normalize formatting outside quotes while preserving literals/identifiers."""
    tokens: list[tuple[str, bool]] = []
    i = 0
    while i < len(sql):
        char = sql[i]
        if char.isspace():
            i += 1
            while i < len(sql) and sql[i].isspace():
                i += 1
            tokens.append((" ", True))
            continue
        if char in ("'", '"', "`", "["):
            closing = "]" if char == "[" else char
            token = [char]
            i += 1
            while i < len(sql):
                token.append(sql[i])
                if sql[i] == closing:
                    if closing != "]" and i + 1 < len(sql) and sql[i + 1] == closing:
                        token.append(sql[i + 1]); i += 2; continue
                    i += 1
                    break
                i += 1
            tokens.append(("".join(token), False))
            continue
        tokens.append((char, False))
        i += 1
    out: list[str] = []
    for index, (token, is_space) in enumerate(tokens):
        if not is_space:
            out.append(token)
            continue
        previous = next((t for t, sp in reversed(tokens[:index]) if not sp), "")
        following = next((t for t, sp in tokens[index + 1:] if not sp), "")
        left = previous[-1:] if previous else ""
        right = following[:1] if following else ""
        if left and right and (left.isalnum() or left in "_$") and (right.isalnum() or right in "_$"):
            out.append(" ")
    return "".join(out)


def _require_exact_sql(connection: sqlite3.Connection, object_type: str, name: str, expected: str) -> None:
    row = connection.execute("SELECT sql FROM sqlite_master WHERE type=? AND name=?", (object_type, name)).fetchone()
    if row is None or _canonical_sql(str(row[0] or "")) != _canonical_sql(expected):
        raise PulseDatabaseError(f"Database schema object {name!r} does not match a supported PulseCLI schema definition.")




@lru_cache(maxsize=6)
def _expected_schema_signature(version: int) -> dict[tuple[str, str], str]:
    """Build a trusted canonical schema from released migration functions."""
    reference = sqlite3.connect(':memory:')
    reference.row_factory = sqlite3.Row
    try:
        reference.execute('PRAGMA foreign_keys=ON')
        if version >= 1:
            reference.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        _migration_1(reference)
        if version >= 2:
            _migration_2(reference)
        if version >= 3:
            _migration_3(reference)
        if version >= 4:
            _migration_4(reference)
        if version >= 5:
            _migration_5(reference)
        return {
            (str(row[0]), str(row[1])): _canonical_sql(str(row[2]))
            for row in reference.execute(
                "SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
            )
        }
    finally:
        reference.close()


def _validate_canonical_schema(connection: sqlite3.Connection, version: int) -> None:
    actual_rows = connection.execute(
        "SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    actual = {(str(row[0]), str(row[1])): _canonical_sql(str(row[2])) for row in actual_rows}
    expected = _expected_schema_signature(version)
    if actual != expected:
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        changed = sorted(key for key in set(actual) & set(expected) if actual[key] != expected[key])
        details = []
        if missing:
            details.append('missing ' + ', '.join(f'{t}:{n}' for t, n in missing))
        if extra:
            details.append('unexpected ' + ', '.join(f'{t}:{n}' for t, n in extra))
        if changed:
            details.append('altered ' + ', '.join(f'{t}:{n}' for t, n in changed))
        raise PulseDatabaseError('Database schema does not match the canonical released PulseCLI version: ' + '; '.join(details) + '.')



def _validate_schema(connection: sqlite3.Connection, version: int) -> None:
    """Validate versioned table definitions, indexes, relationships, and records."""
    if version == 0:
        if not _table_names(connection):
            executable = connection.execute("SELECT type,name FROM sqlite_master WHERE type IN ('trigger','view')").fetchall()
            if executable:
                raise PulseDatabaseError("Uninitialized database contains unexpected executable schema objects.")
            return
        _validate_legacy_v1(connection)
        _validate_canonical_schema(connection, 0)
        return
    if version > LATEST_SCHEMA_VERSION or version < 0:
        raise PulseDatabaseError(f"Unsupported database schema version {version}.")
    executable_objects = connection.execute(
        "SELECT type,name FROM sqlite_master WHERE type IN ('trigger','view')"
    ).fetchall()
    if executable_objects:
        names = ', '.join(f"{row['type']}:{row['name']}" for row in executable_objects)
        raise PulseDatabaseError(f"Database contains unsupported executable schema objects: {names}.")

    _validate_canonical_schema(connection, version)

    required_by_version = {
        1: {
            'subjects': {'id','name','created_at'},
            'attendance': {'id','subject_id','kind','status','occurred_on','note','created_at'},
            'study_sessions': {'id','topic','duration_seconds','started_at','ended_at','session_date','created_at'},
            'schema_migrations': {'version','name','applied_at'},
        },
        2: {
            'subjects': {'id','name','created_at','code','semester_id'},
            'attendance': {'id','subject_id','kind','status','occurred_on','note','created_at','semester_id'},
            'study_sessions': {'id','topic','duration_seconds','started_at','ended_at','session_date','created_at'},
            'semesters': {'id','name','starts_on','ends_on','is_current','created_at'},
            'app_settings': {'setting_key','setting_value','updated_at'},
            'schema_migrations': {'version','name','applied_at'},
        },
        3: {
            'subjects': {'id','name','created_at','code','semester_id','name_key'},
            'attendance': {'id','subject_id','kind','status','occurred_on','note','created_at','semester_id','session_number'},
            'study_sessions': {'id','topic','topic_key','duration_seconds','started_at','ended_at','session_date','created_at','entry_method'},
            'semesters': {'id','name','starts_on','ends_on','is_current','created_at'},
            'app_settings': {'setting_key','setting_value','updated_at'},
            'schema_migrations': {'version','name','applied_at'},
        },
    }
    required_by_version[4] = {
        **required_by_version[3],
        'attendance': required_by_version[3]['attendance'] | {'scheduled_session_id'},
        'timetable_rules': {'id','semester_id','subject_id','weekday','starts_at','ends_at','kind','active_from','active_through','room','note','is_enabled','created_at','updated_at'},
        'timetable_holidays': {'id','semester_id','holiday_on','label','created_at'},
        'scheduled_sessions': {'id','rule_id','recurrence_date','semester_id','subject_id','kind','scheduled_on','starts_at','ends_at','room','note','origin','status','replaces_session_id','cancellation_reason','created_at','updated_at'},
        'timetable_generation': {'covered_from','covered_through','rules_fingerprint','generated_at'},
    }
    required_by_version[5] = {
        **required_by_version[4],
        'scheduled_sessions': required_by_version[4]['scheduled_sessions'] | {'identity_conflict'},
        'timetable_generation': required_by_version[4]['timetable_generation'] | {'rules_snapshot'},
    }
    type_by_table = {
        'subjects': {'id':'INTEGER','name':'TEXT','created_at':'TEXT','code':'TEXT','semester_id':'INTEGER','name_key':'TEXT'},
        'attendance': {'id':'INTEGER','subject_id':'INTEGER','kind':'TEXT','status':'TEXT','occurred_on':'TEXT','note':'TEXT','created_at':'TEXT','semester_id':'INTEGER','session_number':'INTEGER'},
        'study_sessions': {'id':'INTEGER','topic':'TEXT','duration_seconds':'INTEGER','started_at':'TEXT','ended_at':'TEXT','session_date':'TEXT','created_at':'TEXT','topic_key':'TEXT','entry_method':'TEXT'},
        'semesters': {'id':'INTEGER','name':'TEXT','starts_on':'TEXT','ends_on':'TEXT','is_current':'INTEGER','created_at':'TEXT'},
        'app_settings': {'setting_key':'TEXT','setting_value':'TEXT','updated_at':'TEXT'},
        'schema_migrations': {'version':'INTEGER','name':'TEXT','applied_at':'TEXT'},
        'timetable_rules': {'id':'INTEGER','semester_id':'INTEGER','subject_id':'INTEGER','weekday':'INTEGER','starts_at':'TEXT','ends_at':'TEXT','kind':'TEXT','active_from':'TEXT','active_through':'TEXT','room':'TEXT','note':'TEXT','is_enabled':'INTEGER','created_at':'TEXT','updated_at':'TEXT'},
        'timetable_holidays': {'id':'INTEGER','semester_id':'INTEGER','holiday_on':'TEXT','label':'TEXT','created_at':'TEXT'},
        'scheduled_sessions': {'id':'INTEGER','rule_id':'INTEGER','recurrence_date':'TEXT','semester_id':'INTEGER','subject_id':'INTEGER','kind':'TEXT','scheduled_on':'TEXT','starts_at':'TEXT','ends_at':'TEXT','room':'TEXT','note':'TEXT','origin':'TEXT','status':'TEXT','replaces_session_id':'INTEGER','cancellation_reason':'TEXT','created_at':'TEXT','updated_at':'TEXT'},
        'timetable_generation': {'semester_id':'INTEGER','covered_from':'TEXT','covered_through':'TEXT','rules_fingerprint':'TEXT','generated_at':'TEXT'},
    }
    type_by_table['scheduled_sessions']['identity_conflict'] = 'INTEGER'
    type_by_table['timetable_generation']['rules_snapshot'] = 'TEXT'
    required_not_null = {
        'subjects': {'name','created_at'},
        'attendance': {'subject_id','kind','status','occurred_on','note','created_at'},
        'study_sessions': {'topic','duration_seconds','session_date','created_at'},
        'semesters': {'name','is_current','created_at'},
        'app_settings': {'setting_value','updated_at'},
        'schema_migrations': {'name','applied_at'},
        'timetable_rules': {'semester_id','subject_id','weekday','starts_at','ends_at','kind','active_from','active_through','is_enabled','created_at','updated_at'},
        'timetable_holidays': {'semester_id','holiday_on','label','created_at'},
        'scheduled_sessions': {'semester_id','subject_id','kind','scheduled_on','starts_at','ends_at','origin','status','created_at','updated_at'},
        'timetable_generation': {'covered_from','covered_through','rules_fingerprint','generated_at'},
    }
    required_not_null['attendance'] = required_not_null['attendance']
    if version >= 5:
        required_not_null['scheduled_sessions'] = required_not_null['scheduled_sessions'] | {'identity_conflict'}

    for table, expected in required_by_version[version].items():
        if table not in _table_names(connection) or not expected.issubset(_column_names(connection, table)):
            raise PulseDatabaseError(f"Database claims schema version {version}, but table '{table}' is missing required columns.")
        if table in {'subjects','attendance','study_sessions','semesters','timetable_rules','timetable_holidays','scheduled_sessions'}:
            if not _has_primary_key(connection, table, 'id'):
                raise PulseDatabaseError(f"Table '{table}' is missing its required id primary key.")
            if 'autoincrement' not in _table_sql_compact(connection, table):
                raise PulseDatabaseError(f"Table '{table}' is missing the required AUTOINCREMENT identity.")
        if table == 'schema_migrations' and not _has_primary_key(connection, table, 'version'):
            raise PulseDatabaseError("schema_migrations.version must be the primary key.")
        if table == 'timetable_generation' and not _has_primary_key(connection, table, 'semester_id'):
            raise PulseDatabaseError("timetable_generation.semester_id must be the primary key.")
        if table == 'app_settings' and not _has_primary_key(connection, table, 'setting_key'):
            raise PulseDatabaseError("app_settings.setting_key must be the primary key.")
        for column in expected:
            expected_type = type_by_table[table].get(column)
            if expected_type and _column_type(connection, table, column) != expected_type:
                raise PulseDatabaseError(f"Table '{table}' column '{column}' must have declared type {expected_type}.")
        for column in required_not_null.get(table, set()):
            if not _column_is_required(connection, table, column):
                raise PulseDatabaseError(f"Table '{table}' column '{column}' must be NOT NULL.")

    if not _has_unique_columns(connection, 'subjects', ('name',)):
        raise PulseDatabaseError("Subjects table is missing its unique name constraint.")
    if not _foreign_key_matches(connection, 'attendance', 'subjects', 'subject_id', 'id', 'CASCADE'):
        raise PulseDatabaseError("Attendance table is missing its subject foreign key with ON DELETE CASCADE.")
    if version >= 4 and not _foreign_key_matches(connection, 'attendance', 'scheduled_sessions', 'scheduled_session_id', 'id', 'RESTRICT'):
        raise PulseDatabaseError("Attendance table is missing its nullable scheduled-session foreign key with ON DELETE RESTRICT.")
    attendance_sql = _table_sql_compact(connection, 'attendance')
    if "check (kind in ('class', 'lab'))" not in attendance_sql or "check (status in ('attended', 'skipped'))" not in attendance_sql:
        raise PulseDatabaseError("Attendance table is missing the required kind/status CHECK constraints.")
    study_sql = _table_sql_compact(connection, 'study_sessions')
    if version < 3 and 'check (duration_seconds > 0)' not in study_sql:
        raise PulseDatabaseError("Study sessions table is missing the positive-duration CHECK constraint.")
    for index_name, columns in (
        ('idx_attendance_subject_date', ('subject_id','occurred_on')),
        ('idx_study_date', ('session_date',)),
    ):
        if not _has_index(connection, index_name, columns):
            raise PulseDatabaseError(f"Database is missing required index {index_name}.")
    if version < 3 and not _has_index(connection, 'idx_study_topic', ('topic',)):
        raise PulseDatabaseError("Database is missing idx_study_topic.")

    if version >= 2:
        if not _has_unique_columns(connection, 'semesters', ('name',)):
            raise PulseDatabaseError("Semesters table is missing its unique name constraint.")
        if not _foreign_key_matches(connection, 'subjects', 'semesters', 'semester_id', 'id', 'SET NULL'):
            raise PulseDatabaseError("Subjects table is missing its semester foreign key with ON DELETE SET NULL.")
        if not _foreign_key_matches(connection, 'attendance', 'semesters', 'semester_id', 'id', 'SET NULL'):
            raise PulseDatabaseError("Attendance table is missing its semester snapshot foreign key with ON DELETE SET NULL.")
        if not _has_index(connection, 'idx_subjects_semester', ('semester_id',)):
            raise PulseDatabaseError("Database is missing the subject-semester index.")
        if not _has_index(connection, 'idx_attendance_semester', ('semester_id','occurred_on')):
            raise PulseDatabaseError("Database is missing the attendance-semester index.")
        semester_sql = _table_sql_compact(connection, 'semesters')
        if 'check (is_current in (0, 1))' not in semester_sql or 'check (starts_on is null or ends_on is null or starts_on <= ends_on)' not in semester_sql:
            raise PulseDatabaseError("Semesters table is missing required current-state/date CHECK constraints.")
        code_index_sql = _index_sql(connection, 'idx_subjects_code_unique')
        if not _index_is_unique_partial(connection, 'subjects', 'idx_subjects_code_unique', ('code',)) or 'where code is not null and trim(code) <> \'\'' not in code_index_sql:
            raise PulseDatabaseError("Database is missing the correctly filtered unique subject-code index.")
        current_index_sql = _index_sql(connection, 'idx_semesters_one_current')
        if not _index_is_unique_partial(connection, 'semesters', 'idx_semesters_one_current', ('is_current',)) or 'where is_current = 1' not in current_index_sql:
            raise PulseDatabaseError("Database is missing the correctly filtered one-current-semester index.")
        try:
            secondary_target = int(_setting_value(connection, 'attendance_secondary_target'))
            primary_target = int(_setting_value(connection, 'attendance_primary_target'))
        except (TypeError, ValueError, OverflowError) as exc:
            raise PulseDatabaseError("Application attendance thresholds must be valid integer percentage strings.") from exc
        if not (1 <= secondary_target < primary_target <= 99):
            raise PulseDatabaseError("Application attendance settings must satisfy 1 <= secondary < primary <= 99.")
        invalid_subjects = connection.execute("SELECT COUNT(*) FROM subjects WHERE typeof(name)!='text' OR TRIM(name)='' OR (code IS NOT NULL AND typeof(code)!='text')").fetchone()[0]
        if invalid_subjects:
            raise PulseDatabaseError("Database contains invalid subject names or codes.")
        invalid_attendance = connection.execute("SELECT COUNT(*) FROM attendance WHERE typeof(subject_id)!='integer' OR kind NOT IN ('class','lab') OR status NOT IN ('attended','skipped') OR typeof(occurred_on)!='text' OR typeof(note)!='text'").fetchone()[0]
        if invalid_attendance:
            raise PulseDatabaseError("Database contains invalid attendance record fields.")
        invalid_semesters = connection.execute("SELECT COUNT(*) FROM semesters WHERE TRIM(name)='' OR is_current NOT IN (0,1)").fetchone()[0]
        if invalid_semesters:
            raise PulseDatabaseError("Database contains invalid semester records.")
        if version >= 3:
            for study_row in connection.execute("SELECT * FROM study_sessions ORDER BY id").fetchall():
                method = str(study_row["entry_method"])
                if method in {"timer", "manual"} and not measured_study_row_valid(study_row):
                    raise PulseDatabaseError(
                        f"Database contains invalid newly recorded study session ID {study_row['id']}."
                    )

    ledger = connection.execute('SELECT version,name,applied_at FROM schema_migrations ORDER BY version').fetchall()
    expected_ledger = [(v, MIGRATION_NAMES[v]) for v in range(1, version + 1)]
    if any(not isinstance(row['version'], int) or isinstance(row['version'], bool) for row in ledger):
        raise PulseDatabaseError("Migration ledger contains a non-integer version value.")
    actual_ledger = [(row['version'], str(row['name'])) for row in ledger]
    if version >= 1 and actual_ledger == [(1, 'legacy_v1_baseline')] + expected_ledger[1:]:
        expected_ledger[0] = (1, 'legacy_v1_baseline')
    if actual_ledger != expected_ledger:
        raise PulseDatabaseError(f"Migration ledger does not consistently describe schema version {version}.")
    if any(not isinstance(row['applied_at'], str) or not row['applied_at'].strip() for row in ledger):
        raise PulseDatabaseError("Migration ledger contains invalid applied_at timestamps.")

    if connection.execute('PRAGMA foreign_key_check').fetchall():
        raise PulseDatabaseError("Database contains foreign-key violations.")

    if version >= 3:
        unexpected = connection.execute("SELECT type,name FROM sqlite_master WHERE type IN ('trigger','view')").fetchall()
        if unexpected:
            names = ', '.join(f"{row['type']}:{row['name']}" for row in unexpected)
            raise PulseDatabaseError(f"Database contains unsupported executable schema objects: {names}.")
        _require_exact_sql(connection, 'index', 'idx_attendance_session_unique',
            "CREATE UNIQUE INDEX idx_attendance_session_unique ON attendance(subject_id, occurred_on, kind, session_number) WHERE session_number IS NOT NULL")
        expected_attendance_v3 = '''CREATE TABLE attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('class', 'lab')),
            status TEXT NOT NULL CHECK (status IN ('attended', 'skipped')),
            occurred_on TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            semester_id INTEGER REFERENCES semesters(id) ON DELETE SET NULL,
            session_number INTEGER CHECK (session_number IS NULL OR (typeof(session_number)='integer' AND session_number >= 1))
        )'''
        expected_attendance_v4 = '''CREATE TABLE attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('class', 'lab')),
            status TEXT NOT NULL CHECK (status IN ('attended', 'skipped')),
            occurred_on TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            semester_id INTEGER REFERENCES semesters(id) ON DELETE SET NULL,
            session_number INTEGER CHECK (session_number IS NULL OR (typeof(session_number)='integer' AND session_number >= 1)),
            scheduled_session_id INTEGER REFERENCES scheduled_sessions(id) ON DELETE RESTRICT
        )'''
        expected_attendance = expected_attendance_v3 if version == 3 else expected_attendance_v4
        expected_study = '''CREATE TABLE study_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            topic TEXT NOT NULL,
            topic_key TEXT NOT NULL,
            duration_seconds INTEGER NOT NULL,
            started_at TEXT,
            ended_at TEXT,
            session_date TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            entry_method TEXT NOT NULL CHECK (entry_method IN ('timer','manual','legacy')),
            CHECK (entry_method='legacy' OR (
                length(trim(topic)) > 0
                AND typeof(duration_seconds)='integer'
                AND duration_seconds BETWEEN 1 AND 86400
                AND ((entry_method='manual' AND started_at IS NULL AND ended_at IS NULL)
                  OR (entry_method='timer' AND started_at IS NOT NULL AND ended_at IS NOT NULL
                      AND julianday(started_at) IS NOT NULL
                      AND julianday(ended_at) IS NOT NULL
                      AND julianday(ended_at) >= julianday(started_at)))
            ))
        )'''
        expected_settings = '''CREATE TABLE app_settings (
            setting_key TEXT PRIMARY KEY NOT NULL,
            setting_value TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )'''
        _require_exact_sql(connection, 'table', 'attendance', expected_attendance)
        _require_exact_sql(connection, 'table', 'study_sessions', expected_study)
        _require_exact_sql(connection, 'table', 'app_settings', expected_settings)
        expected_indexes = {
            'idx_attendance_subject_date', 'idx_study_date', 'idx_subjects_code_unique',
            'idx_subjects_semester', 'idx_attendance_semester', 'idx_semesters_one_current',
            'idx_attendance_session_unique', 'idx_subjects_name_key', 'idx_study_topic_key',
        }
        if version >= 4:
            expected_indexes |= {
                'idx_timetable_rules_natural', 'idx_timetable_rules_semester_weekday',
                'idx_timetable_rules_subject_semester', 'idx_timetable_holidays_semester_date',
                'idx_scheduled_sessions_recurrence', 'idx_scheduled_sessions_semester_date_status',
                'idx_scheduled_sessions_subject_kind_date', 'idx_scheduled_sessions_rule_id',
                'idx_attendance_scheduled_session_unique',
            }
        if version >= 5:
            expected_indexes.add('idx_scheduled_sessions_active_identity')
        actual_indexes = {str(row[0]) for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
        )}
        if actual_indexes != expected_indexes:
            raise PulseDatabaseError("Database contains missing or unexpected PulseCLI indexes.")
        session_check = "check (session_number is null or (typeof(session_number)='integer' and session_number >= 1))"
        if session_check not in attendance_sql:
            raise PulseDatabaseError("Attendance session_number CHECK constraint is missing or incomplete.")
        session_index_sql = _index_sql(connection, 'idx_attendance_session_unique')
        if not _index_is_unique_partial(connection, 'attendance', 'idx_attendance_session_unique', ('subject_id','occurred_on','kind','session_number')) or 'where session_number is not null' not in session_index_sql:
            raise PulseDatabaseError("Database is missing the correctly filtered unique attendance session identity index.")
        if _column_type(connection, 'subjects', 'name_key') != 'TEXT' or not _column_is_required(connection, 'subjects', 'name_key') or not _has_index(connection, 'idx_subjects_name_key', ('name_key',)):
            raise PulseDatabaseError("Database is missing the required Unicode subject-name key or index.")
        if not _has_index(connection, 'idx_study_topic_key', ('topic_key',)):
            raise PulseDatabaseError("Database is missing the study topic normalization index.")
        study_required_tokens = (
            "check (entry_method in ('timer','manual','legacy'))",
            "check (entry_method='legacy' or (",
            "typeof(duration_seconds)='integer'",
            'duration_seconds between 1 and 86400',
            "entry_method='manual' and started_at is null and ended_at is null",
            "entry_method='timer' and started_at is not null and ended_at is not null",
            'julianday(started_at) is not null',
            'julianday(ended_at) is not null',
            'julianday(ended_at) >= julianday(started_at)',
        )
        if any(token not in study_sql for token in study_required_tokens):
            raise PulseDatabaseError("Study sessions table is missing required duration/timestamp CHECK constraints.")
        if not _column_is_required(connection, 'study_sessions', 'topic_key') or not _column_is_required(connection, 'study_sessions', 'entry_method'):
            raise PulseDatabaseError("Study topic_key and entry_method columns must be NOT NULL.")
        if not _column_is_required(connection, 'app_settings', 'setting_key'):
            raise PulseDatabaseError("app_settings.setting_key must be explicitly NOT NULL in schema v3.")
        bad_attendance = connection.execute("SELECT COUNT(*) FROM attendance WHERE session_number IS NOT NULL AND (typeof(session_number)!='integer' OR session_number<1)").fetchone()[0]
        if bad_attendance:
            raise PulseDatabaseError("Attendance contains invalid resolved session identities.")
        if any(str(row['name_key']) != normalize_name(str(row['name'])) for row in connection.execute('SELECT name,name_key FROM subjects')):
            raise PulseDatabaseError("Subject Unicode name keys are inconsistent with their display names.")
        if any(str(row['topic_key']) != normalize_name(str(row['topic'])) for row in connection.execute('SELECT topic,topic_key FROM study_sessions')):
            raise PulseDatabaseError("Study topic keys are inconsistent with their display names.")
        duplicates = connection.execute("SELECT COUNT(*) FROM (SELECT subject_id,occurred_on,kind,session_number FROM attendance WHERE session_number IS NOT NULL GROUP BY subject_id,occurred_on,kind,session_number HAVING COUNT(*)>1)").fetchone()[0]
        if duplicates:
            raise PulseDatabaseError("Database contains duplicate resolved attendance session identities.")
        invalid_new_study = connection.execute("""SELECT COUNT(*) FROM study_sessions WHERE entry_method!='legacy' AND (
            typeof(topic)!='text' OR typeof(topic_key)!='text' OR TRIM(topic)='' OR
            typeof(duration_seconds)!='integer' OR duration_seconds<1 OR duration_seconds>86400 OR
            typeof(session_date)!='text' OR date(session_date) IS NULL OR session_date!=date(session_date)
            OR date(session_date)>date('now','localtime') OR typeof(entry_method)!='text' OR
            (entry_method='manual' AND (started_at IS NOT NULL OR ended_at IS NOT NULL)) OR
            (entry_method='timer' AND (typeof(started_at)!='text' OR typeof(ended_at)!='text' OR
                julianday(started_at) IS NULL OR julianday(ended_at) IS NULL OR julianday(ended_at)<julianday(started_at)))
        )""").fetchone()[0]
        if invalid_new_study:
            raise PulseDatabaseError("Database contains new study records that violate study-session constraints.")
        for timer_row in connection.execute(
            "SELECT id,started_at,ended_at FROM study_sessions WHERE entry_method='timer'"
        ):
            try:
                start = datetime.fromisoformat(str(timer_row['started_at']))
                end = datetime.fromisoformat(str(timer_row['ended_at']))
                if (start.tzinfo is None) != (end.tzinfo is None):
                    raise ValueError("mixed timezone convention")
                now = datetime.now(start.tzinfo) if start.tzinfo is not None else datetime.now()
                start_cmp = start.astimezone(timezone.utc) if start.tzinfo is not None else start
                end_cmp = end.astimezone(timezone.utc) if end.tzinfo is not None else end
                now_cmp = now.astimezone(timezone.utc) if now.tzinfo is not None else now
                if start_cmp > now_cmp or end_cmp > now_cmp:
                    raise ValueError("future timer timestamp")
            except (TypeError, ValueError, OverflowError) as exc:
                raise PulseDatabaseError(
                    f"Database contains invalid or future measured study timestamps (record #{timer_row['id']})."
                ) from exc
        try:
            primary = int(_setting_value(connection, 'attendance_primary_target'))
            secondary = int(_setting_value(connection, 'attendance_secondary_target'))
        except (ValueError, TypeError) as exc:
            raise PulseDatabaseError("Application attendance settings are invalid.") from exc
        if not (1 <= secondary < primary <= 99):
            raise PulseDatabaseError("Application attendance thresholds must satisfy 1 <= secondary < primary <= 99.")




def _validate_v4_domain_data(connection: sqlite3.Connection, version: int = 4) -> None:
    """Validate timetable rows, links, quarantine markers and generation coverage."""
    from pulsecli.timetable_validation import (
        parse_iso_date, validate_time_range, validate_weekday, rules_fingerprint,
    )

    semesters = {
        int(row["id"]): row
        for row in connection.execute("SELECT id,starts_on,ends_on FROM semesters")
    }
    subjects = {
        int(row["id"]): row
        for row in connection.execute("SELECT id,semester_id FROM subjects")
    }

    def semester_bounds(semester_id: int) -> tuple[date, date]:
        row = semesters.get(semester_id)
        if row is None or row["starts_on"] is None or row["ends_on"] is None:
            raise PulseDatabaseError(f"Timetable data references semester #{semester_id} without valid date boundaries.")
        try:
            first = parse_iso_date(row["starts_on"], "Semester start")
            last = parse_iso_date(row["ends_on"], "Semester end")
        except ValueError as exc:
            raise PulseDatabaseError(f"Timetable data references semester #{semester_id} with invalid dates: {exc}") from exc
        if first > last:
            raise PulseDatabaseError(f"Semester #{semester_id} has reversed timetable date boundaries.")
        return first, last

    rule_rows = connection.execute("SELECT * FROM timetable_rules ORDER BY id").fetchall()
    rules: dict[int, sqlite3.Row] = {}
    for row in rule_rows:
        rid = int(row["id"])
        sid = int(row["semester_id"])
        subject = subjects.get(int(row["subject_id"]))
        if subject is None or subject["semester_id"] is None or int(subject["semester_id"]) != sid:
            raise PulseDatabaseError(f"Timetable rule #{rid} does not match its subject's current semester assignment.")
        first, last = semester_bounds(sid)
        try:
            weekday = validate_weekday(row["weekday"])
            start, end = validate_time_range(row["starts_at"], row["ends_at"])
            active_from = parse_iso_date(row["active_from"], "Rule active-from")
            active_through = parse_iso_date(row["active_through"], "Rule active-through")
        except ValueError as exc:
            raise PulseDatabaseError(f"Timetable rule #{rid} is invalid: {exc}") from exc
        if (start != row["starts_at"] or end != row["ends_at"] or active_from > active_through
                or active_from < first or active_through > last or row["kind"] not in ("class", "lab")
                or row["is_enabled"] not in (0, 1)
                or (row["room"] is not None and not isinstance(row["room"], str))
                or (row["note"] is not None and not isinstance(row["note"], str))):
            raise PulseDatabaseError(f"Timetable rule #{rid} contains invalid kind, range, time, or enabled state.")
        if not row["is_enabled"] and connection.execute(
            "SELECT 1 FROM scheduled_sessions WHERE rule_id=? LIMIT 1", (rid,)
        ).fetchone():
            raise PulseDatabaseError(f"Disabled timetable rule #{rid} has materialized occurrences; review the rule/occurrence relationship.")
        rules[rid] = row

    holidays: set[tuple[int, str]] = set()
    for row in connection.execute("SELECT id,semester_id,holiday_on FROM timetable_holidays ORDER BY id"):
        hid = int(row["id"])
        sid = int(row["semester_id"])
        first, last = semester_bounds(sid)
        try:
            holiday = parse_iso_date(row["holiday_on"], "Holiday date")
        except ValueError as exc:
            raise PulseDatabaseError(f"Holiday #{hid} has an invalid date: {exc}") from exc
        if not first <= holiday <= last:
            raise PulseDatabaseError(f"Holiday #{hid} falls outside its semester date range.")
        label_row = connection.execute("SELECT label FROM timetable_holidays WHERE id=?", (hid,)).fetchone()
        if label_row is None or not isinstance(label_row["label"], str):
            raise PulseDatabaseError(f"Holiday #{hid} has an invalid label.")
        holidays.add((sid, holiday.isoformat()))

    sessions: dict[int, sqlite3.Row] = {
        int(row["id"]): row for row in connection.execute("SELECT * FROM scheduled_sessions ORDER BY id")
    }
    for session_id, row in sessions.items():
        sid = int(row["semester_id"])
        subject = subjects.get(int(row["subject_id"]))
        first, last = semester_bounds(sid)
        if subject is None or subject["semester_id"] is None or int(subject["semester_id"]) != sid:
            raise PulseDatabaseError(f"Scheduled session #{session_id} does not match its subject's semester assignment.")
        try:
            scheduled = parse_iso_date(row["scheduled_on"], "Scheduled date")
            start, end = validate_time_range(row["starts_at"], row["ends_at"])
            recurrence = parse_iso_date(row["recurrence_date"], "Recurrence date") if row["recurrence_date"] is not None else None
        except ValueError as exc:
            raise PulseDatabaseError(f"Scheduled session #{session_id} is invalid: {exc}") from exc
        if (not first <= scheduled <= last or start != row["starts_at"] or end != row["ends_at"]
                or row["kind"] not in ("class", "lab") or row["status"] not in ("scheduled", "cancelled")
                or (row["room"] is not None and not isinstance(row["room"], str))
                or (row["note"] is not None and not isinstance(row["note"], str))
                or (row["cancellation_reason"] is not None and not isinstance(row["cancellation_reason"], str))):
            raise PulseDatabaseError(f"Scheduled session #{session_id} has invalid dates, times, kind, or status.")
        if version >= 5 and (not isinstance(row["identity_conflict"], int)
                or isinstance(row["identity_conflict"], bool)
                or int(row["identity_conflict"]) not in (0, 1)):
            raise PulseDatabaseError(f"Scheduled session #{session_id} has an invalid duplicate-identity quarantine marker.")
        origin = str(row["origin"])
        if origin == "recurring":
            rule = rules.get(int(row["rule_id"])) if row["rule_id"] is not None else None
            if (rule is None or recurrence is None or recurrence != scheduled
                    or int(rule["semester_id"]) != sid or int(rule["subject_id"]) != int(row["subject_id"])
                    or str(rule["kind"]) != str(row["kind"])
                    or str(rule["starts_at"]) != str(row["starts_at"])
                    or str(rule["ends_at"]) != str(row["ends_at"])
                    or not parse_iso_date(rule["active_from"]) <= recurrence <= parse_iso_date(rule["active_through"])
                    or recurrence.isoweekday() != int(rule["weekday"])
                    or row["replaces_session_id"] is not None):
                raise PulseDatabaseError(f"Recurring scheduled session #{session_id} is inconsistent with its rule.")
        elif origin == "additional":
            if row["rule_id"] is not None or recurrence is not None or row["replaces_session_id"] is not None:
                raise PulseDatabaseError(f"Additional scheduled session #{session_id} has inconsistent origin links.")
        elif origin == "rescheduled":
            original = sessions.get(int(row["replaces_session_id"])) if row["replaces_session_id"] is not None else None
            if (row["rule_id"] is not None or recurrence is not None or original is None
                    or original["status"] != "cancelled" or original["cancellation_reason"] != "rescheduled"
                    or int(original["semester_id"]) != sid or int(original["subject_id"]) != int(row["subject_id"])
                    or str(original["kind"]) != str(row["kind"])
                    or (str(original["scheduled_on"]) == str(row["scheduled_on"])
                        and str(original["starts_at"]) == str(row["starts_at"])
                        and str(original["ends_at"]) == str(row["ends_at"]))):
                raise PulseDatabaseError(f"Rescheduled occurrence #{session_id} has an inconsistent replacement relationship.")
        else:
            raise PulseDatabaseError(f"Scheduled session #{session_id} has an unsupported origin.")
        if row["status"] == "scheduled" and row["cancellation_reason"] is not None:
            raise PulseDatabaseError(f"Scheduled session #{session_id} has a cancellation reason while still scheduled.")
        if row["status"] == "cancelled" and not str(row["cancellation_reason"] or "").strip():
            raise PulseDatabaseError(f"Cancelled session #{session_id} is missing its cancellation reason.")
        if (sid, str(row["scheduled_on"])) in holidays and row["status"] != "cancelled":
            raise PulseDatabaseError(f"Scheduled session #{session_id} remains active on a recorded holiday.")

    duplicate_groups = connection.execute(
        """SELECT semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,
                  GROUP_CONCAT(id) AS ids,COUNT(*) AS n,
                  MIN(identity_conflict) AS min_conflict,MAX(identity_conflict) AS max_conflict
           FROM scheduled_sessions WHERE status='scheduled'
           GROUP BY semester_id,subject_id,kind,scheduled_on,starts_at,ends_at
           HAVING COUNT(*)>1""" if version >= 5 else
        """SELECT semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,
                  GROUP_CONCAT(id) AS ids,COUNT(*) AS n
           FROM scheduled_sessions WHERE status='scheduled'
           GROUP BY semester_id,subject_id,kind,scheduled_on,starts_at,ends_at
           HAVING COUNT(*)>1"""
    ).fetchall()
    if version >= 5:
        for group in duplicate_groups:
            if int(group["min_conflict"]) != 1 or int(group["max_conflict"]) != 1:
                raise PulseDatabaseError(
                    "Active scheduled occurrences contain duplicate physical identities without complete quarantine: "
                    f"occurrence IDs {group['ids']}. Resolve explicitly before backup or restore."
                )

    for row in connection.execute("SELECT id,scheduled_session_id,subject_id,semester_id,kind,status,occurred_on,session_number FROM attendance WHERE scheduled_session_id IS NOT NULL ORDER BY id"):
        record_id = int(row["id"])
        session = sessions.get(int(row["scheduled_session_id"]))
        if (session is None or session["status"] != "scheduled" or row["session_number"] is None
                or int(row["subject_id"]) != int(session["subject_id"])
                or row["semester_id"] is None or int(row["semester_id"]) != int(session["semester_id"])
                or str(row["kind"]) != str(session["kind"])
                or str(row["occurred_on"]) != str(session["scheduled_on"])):
            raise PulseDatabaseError(f"Attendance record #{record_id} is inconsistent with its linked scheduled occurrence.")

    for session_id, row in sessions.items():
        if row["status"] == "cancelled" and row["cancellation_reason"] == "rescheduled":
            if connection.execute(
                "SELECT 1 FROM scheduled_sessions WHERE replaces_session_id=?", (session_id,)
            ).fetchone() is None:
                raise PulseDatabaseError(f"Cancelled occurrence #{session_id} is marked rescheduled but has no replacement occurrence.")

    generation_query = (
        "SELECT semester_id,covered_from,covered_through,rules_fingerprint,generated_at,rules_snapshot FROM timetable_generation"
        if version >= 5 else
        "SELECT semester_id,covered_from,covered_through,rules_fingerprint,generated_at FROM timetable_generation"
    )
    for row in connection.execute(generation_query):
        sid = int(row["semester_id"])
        first, last = semester_bounds(sid)
        try:
            covered_first = parse_iso_date(row["covered_from"], "Generation coverage start")
            covered_last = parse_iso_date(row["covered_through"], "Generation coverage end")
        except ValueError as exc:
            raise PulseDatabaseError(f"Semester #{sid} has invalid timetable generation coverage: {exc}") from exc
        if (covered_first != first or covered_last != last or not isinstance(row["rules_fingerprint"], str)
                or len(str(row["rules_fingerprint"])) != 64 or not str(row["generated_at"]).strip()):
            raise PulseDatabaseError(f"Semester #{sid} has invalid timetable generation coverage metadata.")
        if version >= 5 and row["rules_snapshot"] is not None:
            import hashlib, json
            if not isinstance(row["rules_snapshot"], str):
                raise PulseDatabaseError(f"Semester #{sid} has invalid timetable rule-snapshot metadata.")
            try:
                snapshot = json.loads(row["rules_snapshot"])
            except (TypeError, ValueError) as exc:
                raise PulseDatabaseError(f"Semester #{sid} has malformed timetable rule-snapshot metadata.") from exc
            if not isinstance(snapshot, list) or hashlib.sha256(row["rules_snapshot"].encode("utf-8")).hexdigest() != str(row["rules_fingerprint"]):
                raise PulseDatabaseError(f"Semester #{sid} has inconsistent timetable rule-snapshot metadata.")

def _setting_value(connection: sqlite3.Connection, key: str) -> str:
    row = connection.execute('SELECT setting_value FROM app_settings WHERE setting_key=?', (key,)).fetchone()
    if row is None or not isinstance(row[0], str):
        raise PulseDatabaseError(f"Application setting '{key}' is missing or invalid.")
    return str(row[0])


def _automatic_backup(connection: sqlite3.Connection, path: Path, version: int) -> Path:
    """Create a non-overwriting, verified backup before schema modification."""
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup_path = path.with_name(f"{path.stem}.pre-migration-v{version}-{stamp}-{uuid.uuid4().hex[:6]}{path.suffix or '.db'}")
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f'.{backup_path.name}.', suffix='.tmp', dir=backup_path.parent)
    os.close(fd)
    temp = Path(temp_name)
    target: sqlite3.Connection | None = None
    try:
        target = sqlite3.connect(str(temp), timeout=10.0)
        connection.backup(target)
        if str(target.execute('PRAGMA integrity_check').fetchone()[0]).lower() != 'ok':
            raise PulseDatabaseError('Automatic pre-migration backup failed integrity_check.')
        target.close()
        target = None
        _validate_database_file(temp)
        os.replace(temp, backup_path)
        return backup_path
    except Exception as exc:
        if target is not None:
            target.close()
        temp.unlink(missing_ok=True)
        if isinstance(exc, PulseDatabaseError):
            raise
        raise PulseDatabaseError(f'Could not create a verified pre-migration backup: {exc}') from exc


def _ensure_migrated(connection: sqlite3.Connection, path: Path | None = None) -> None:
    """Run all required migrations in one atomic transaction."""
    try:
        version = int(connection.execute('PRAGMA user_version').fetchone()[0])
        if version > LATEST_SCHEMA_VERSION:
            raise PulseDatabaseError(f"Database schema version {version} is newer than this PulseCLI release supports ({LATEST_SCHEMA_VERSION}).")
        _validate_schema(connection, version)
        has_user_tables = bool(_table_names(connection))
        if version < LATEST_SCHEMA_VERSION and has_user_tables and path is not None and str(path) != ':memory:':
            _automatic_backup(connection, path, version)
        connection.execute('BEGIN IMMEDIATE')
        # Re-read after obtaining the writer lock: another initializer may have
        # completed while this connection was waiting.
        version = int(connection.execute('PRAGMA user_version').fetchone()[0])
        if version > LATEST_SCHEMA_VERSION:
            raise PulseDatabaseError(f"Database schema version {version} is newer than this PulseCLI release supports ({LATEST_SCHEMA_VERSION}).")
        _validate_schema(connection, version)
        if version == 0 and _table_names(connection):
            connection.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            connection.execute("INSERT INTO schema_migrations(version,name) VALUES (1,'legacy_v1_baseline')")
            connection.execute('PRAGMA user_version=1')
            version = 1
        elif version == 0:
            # New databases need the ledger before migration 1 is recorded.
            connection.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        migrations = {1: _migration_1, 2: _migration_2, 3: _migration_3, 4: _migration_4, 5: _migration_5}
        while version < LATEST_SCHEMA_VERSION:
            next_version = version + 1
            migrations[next_version](connection)
            connection.execute(
                'INSERT INTO schema_migrations(version,name) VALUES (?,?)',
                (next_version, MIGRATION_NAMES[next_version]),
            )
            connection.execute(f'PRAGMA user_version={next_version}')
            version = next_version
        _validate_schema(connection, version)
        if version >= 4:
            _validate_v4_domain_data(connection, version)
        connection.commit()
    except PulseDatabaseError:
        if connection.in_transaction:
            connection.rollback()
        raise
    except Exception as exc:
        if connection.in_transaction:
            connection.rollback()
        raise PulseDatabaseError(f"Database initialization or migration failed; the migration transaction was rolled back: {exc}") from exc


def _connect(path: Path | str) -> sqlite3.Connection:
    connection = sqlite3.connect(str(path), timeout=30.0)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=ON')
    connection.execute('PRAGMA busy_timeout=30000')
    return connection


@contextmanager
def get_connection(path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """Open a connection while holding PulseCLI's bounded path-specific process lock."""
    db_path = resolve_db_path(path)
    if str(db_path) != ':memory:':
        db_path = db_path.resolve()
        try:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise PulseDatabaseError(f"Cannot create database directory '{db_path.parent}': {exc}") from exc
    if str(db_path) == ':memory:':
        lock_context = nullcontext()
    else:
        lock_context = _database_operation_lock(db_path)
    with lock_context:
        connection: sqlite3.Connection | None = None
        try:
            if str(db_path) != ':memory:':
                _assert_single_link_database_file(db_path)
            connection = _connect(db_path)
            if str(db_path) != ':memory:':
                _assert_single_link_database_file(db_path)
            _ensure_migrated(connection, None if str(db_path) == ':memory:' else db_path)
            yield connection
            connection.commit()
        except PulseDatabaseError:
            if connection is not None:
                connection.rollback()
            raise
        except sqlite3.Error as exc:
            if connection is not None:
                connection.rollback()
            raise PulseDatabaseError(f"SQLite operation failed for '{db_path}': {exc}") from exc
        finally:
            if connection is not None:
                connection.close()


@contextmanager
def get_readonly_connection(path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """Inspect a database under the same coordination lock as mutations/restores."""
    db_path = resolve_db_path(path).resolve()
    if not db_path.exists():
        raise PulseDatabaseError(f"Database does not exist: '{db_path}'. Run 'pulse init' to create it.")
    with _database_operation_lock(db_path):
        _assert_single_link_database_file(db_path)
        uri = db_path.as_uri() + '?mode=ro'
        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(uri, uri=True, timeout=5.0)
            connection.row_factory = sqlite3.Row
            version = int(connection.execute('PRAGMA user_version').fetchone()[0])
            if version > LATEST_SCHEMA_VERSION:
                raise PulseDatabaseError(f"Database schema version {version} is newer than this PulseCLI release supports ({LATEST_SCHEMA_VERSION}).")
            _validate_schema(connection, version)
            if version >= 4:
                _validate_v4_domain_data(connection, version)
            yield connection
        except PulseDatabaseError:
            raise
        except sqlite3.Error as exc:
            raise PulseDatabaseError(f"Cannot inspect database '{db_path}': {exc}") from exc
        finally:
            if connection is not None:
                connection.close()


def schema_status(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    if 'schema_migrations' not in _table_names(connection):
        return []
    return connection.execute('SELECT version,name,applied_at FROM schema_migrations ORDER BY version').fetchall()


def _validate_database_file(path: Path) -> int:
    path = path.expanduser().resolve()
    if not path.exists() or not path.is_file():
        raise PulseDatabaseError(f"Database file does not exist: '{path}'.")
    _assert_single_link_database_file(path, "Database file")
    try:
        uri = path.resolve().as_uri() + '?mode=ro'
        connection = sqlite3.connect(uri, uri=True, timeout=10.0)
        connection.row_factory = sqlite3.Row
        try:
            result = str(connection.execute('PRAGMA integrity_check').fetchone()[0])
            if result.lower() != 'ok':
                raise PulseDatabaseError(f"Database integrity check failed for '{path}': {result}.")
            version = int(connection.execute('PRAGMA user_version').fetchone()[0])
            if version == 0 and not _table_names(connection):
                raise PulseDatabaseError(f"Database '{path}' is empty and has not been initialized by PulseCLI.")
            if version > LATEST_SCHEMA_VERSION:
                raise PulseDatabaseError(f"'{path}' uses schema version {version}; this release supports up to {LATEST_SCHEMA_VERSION}.")
            _validate_schema(connection, version)
            if version >= 4:
                _validate_v4_domain_data(connection, version)
            if version >= 3:
                for attendance_row in connection.execute(
                    "SELECT id,occurred_on FROM attendance WHERE session_number IS NOT NULL ORDER BY id"
                ):
                    if parse_canonical_attendance_date(attendance_row["occurred_on"]) is None:
                        raise PulseDatabaseError(
                            "Database contains a newly resolved attendance record with an invalid, noncanonical, "
                            f"or future date (record #{attendance_row['id']})."
                        )
            return version
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise PulseDatabaseError(f"Cannot validate database '{path}': {exc}") from exc


def _write_sqlite_copy(source_path: Path, destination_path: Path) -> None:
    source = target = None
    try:
        source_uri = source_path.resolve().as_uri() + '?mode=ro'
        source = sqlite3.connect(source_uri, uri=True, timeout=30.0)
        target = sqlite3.connect(str(destination_path), timeout=30.0)
        source.backup(target)
        if str(target.execute('PRAGMA integrity_check').fetchone()[0]).lower() != 'ok':
            raise PulseDatabaseError('Created database copy failed integrity_check.')
    except sqlite3.Error as exc:
        raise PulseDatabaseError(f'SQLite backup operation failed: {exc}') from exc
    finally:
        if target is not None:
            target.close()
        if source is not None:
            source.close()


def _backup_database_unlocked(source_path: Path | str, destination_path: Path | str, *, overwrite: bool = False) -> Path:
    source = resolve_db_path(source_path)
    destination = Path(destination_path).expanduser().resolve()
    if str(source) == ':memory:':
        raise PulseDatabaseError('A temporary in-memory database cannot be backed up by path.')
    source = source.resolve()
    _assert_safe_database_destination(destination)
    _assert_single_link_database_file(source, "Backup source")
    _assert_single_link_database_file(destination, "Backup destination")
    if source == destination:
        raise PulseDatabaseError('Backup destination must differ from the active database path.')
    if destination.exists() and not overwrite:
        raise PulseDatabaseError(f"Backup destination already exists: '{destination}'. Use --force to overwrite it.")
    _validate_database_file(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f'.{destination.name}.', suffix='.tmp', dir=destination.parent)
    os.close(fd)
    temp = Path(temp_name)
    try:
        _write_sqlite_copy(source, temp)
        _validate_database_file(temp)
        if destination.exists() and not overwrite:
            raise PulseDatabaseError(f"Backup destination already exists: '{destination}'.")
        _assert_single_link_database_file(destination, "Backup destination")
        os.replace(temp, destination)
    except Exception:
        temp.unlink(missing_ok=True)
        raise
    return destination



def backup_database(source_path: Path | str, destination_path: Path | str, *, overwrite: bool = False) -> Path:
    source = resolve_db_path(source_path)
    destination = Path(destination_path).expanduser().resolve()
    if str(source) == ':memory:':
        raise PulseDatabaseError('A temporary in-memory database cannot be backed up by path.')
    source = source.resolve()
    if _same_filesystem_path(source, destination):
        raise PulseDatabaseError('Backup source and destination must be different files.')
    held = getattr(_LOCK_LOCAL_STATE, "held", {}) or {}
    if str(destination) in held:
        raise PulseDatabaseError(
            "Cannot replace a destination database while this thread already holds its live connection."
        )
    _assert_safe_database_destination(destination)
    _assert_single_link_database_file(source, "Backup source")
    _assert_single_link_database_file(destination, "Backup destination")
    with _database_operation_locks([source, destination]):
        _assert_single_link_database_file(source, "Backup source")
        _assert_single_link_database_file(destination, "Backup destination")
        _assert_no_sqlite_sidecars(destination)
        return _backup_database_unlocked(source, destination, overwrite=overwrite)

def _restore_database_unlocked(backup_path: Path | str, destination_path: Path | str, *, keep_current: bool = True) -> tuple[Path, Path | None]:
    """Stage and validate a backup before replacing the live DB.

    Exclusive access is required: close all PulseCLI processes and tools using
    the database before restore. A live SQLite EXCLUSIVE lock and WAL-sidecar
    check are attempted before replacement; the caller must not race another
    process which ignores PulseCLI's exclusive-access rule.
    """
    backup = Path(backup_path).expanduser().resolve()
    destination = resolve_db_path(destination_path)
    if str(destination) == ':memory:':
        raise PulseDatabaseError('Cannot restore a file backup into an in-memory database.')
    destination = destination.resolve()
    _assert_safe_database_destination(destination)
    _assert_single_link_database_file(backup, "Restore source")
    _assert_single_link_database_file(destination, "Restore destination")
    if backup == destination:
        raise PulseDatabaseError('Restore source must differ from the active database path.')
    _validate_database_file(backup)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if any(destination.with_name(destination.name + suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
        raise PulseDatabaseError('Restore requires exclusive access. Close all PulseCLI processes and remove no files manually; retry after SQLite connections have closed.')
    fd, temp_name = tempfile.mkstemp(prefix=f'.{destination.name}.restore.', suffix='.tmp', dir=destination.parent)
    os.close(fd)
    temporary = Path(temp_name)
    safety_path: Path | None = None
    try:
        _write_sqlite_copy(backup, temporary)
        # Migrate staged backup only. Automatic migration creates a verified
        # sidecar backup of the staged file, never of the active database.
        staged_connection = _connect(temporary)
        try:
            _ensure_migrated(staged_connection, None)
        finally:
            staged_connection.close()
        _validate_database_file(temporary)
        lock = None
        if destination.exists():
            # Preserve a validated current database before taking the exclusive
            # replacement lock. If the current file is corrupt, retain its raw
            # bytes instead; a bad active file must not block recovery.
            if keep_current:
                stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
                safety_path = destination.with_name(f'{destination.stem}.pre-restore-{stamp}-{uuid.uuid4().hex[:6]}{destination.suffix or ".db"}')
                try:
                    _backup_database_unlocked(destination, safety_path, overwrite=False)
                except PulseDatabaseError:
                    shutil.copy2(destination, safety_path)
            try:
                lock = _connect(destination)
                lock.execute('BEGIN EXCLUSIVE')
                lock.commit()
            except sqlite3.DatabaseError as exc:
                # A lock/busy error means another SQLite user may still be
                # active. Never replace the file in that case, even though a
                # safety copy exists. A genuinely corrupt file is recoverable
                # once its raw bytes have been preserved.
                message = str(exc).casefold()
                if isinstance(exc, sqlite3.OperationalError) and ('locked' in message or 'busy' in message):
                    raise PulseDatabaseError('Could not obtain an exclusive restore lock; close all database users and retry.') from exc
                if safety_path is None or not safety_path.exists():
                    raise PulseDatabaseError('Could not obtain an exclusive restore lock; close all database users and retry.') from exc
            finally:
                if lock is not None:
                    lock.close()
        _assert_single_link_database_file(destination, "Restore destination")
        os.replace(temporary, destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return destination, safety_path


def restore_database(backup_path: Path | str, destination_path: Path | str, *, keep_current: bool = True) -> tuple[Path, Path | None]:
    destination = resolve_db_path(destination_path)
    if str(destination) == ':memory:':
        raise PulseDatabaseError('Cannot restore a file backup into an in-memory database.')
    backup = Path(backup_path).expanduser().resolve()
    destination = destination.resolve()
    if _same_filesystem_path(backup, destination):
        raise PulseDatabaseError('Restore source and destination must be different files.')
    held = getattr(_LOCK_LOCAL_STATE, "held", {}) or {}
    if str(destination) in held:
        raise PulseDatabaseError(
            "Cannot replace a destination database while this thread already holds its live connection."
        )
    _assert_safe_database_destination(destination)
    _assert_single_link_database_file(backup, "Restore source")
    _assert_single_link_database_file(destination, "Restore destination")
    with _database_operation_locks([backup, destination]):
        _assert_single_link_database_file(backup, "Restore source")
        _assert_single_link_database_file(destination, "Restore destination")
        _assert_no_sqlite_sidecars(destination)
        return _restore_database_unlocked(backup, destination, keep_current=keep_current)
