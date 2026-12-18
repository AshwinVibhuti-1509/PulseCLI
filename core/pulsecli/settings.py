"""Validated application settings persisted in SQLite."""

from __future__ import annotations

import sqlite3

DEFAULT_PRIMARY_TARGET = 85
DEFAULT_SECONDARY_TARGET = 75


def get_attendance_targets(connection: sqlite3.Connection) -> tuple[int, int]:
    rows = connection.execute(
        """SELECT setting_key, setting_value FROM app_settings
           WHERE setting_key IN ('attendance_primary_target', 'attendance_secondary_target')"""
    ).fetchall()
    values = {str(row["setting_key"]): int(row["setting_value"]) for row in rows}
    return (
        values.get("attendance_primary_target", DEFAULT_PRIMARY_TARGET),
        values.get("attendance_secondary_target", DEFAULT_SECONDARY_TARGET),
    )


def set_attendance_targets(
    connection: sqlite3.Connection,
    primary: int,
    secondary: int,
) -> tuple[int, int]:
    if (
        not isinstance(primary, int) or isinstance(primary, bool)
        or not isinstance(secondary, int) or isinstance(secondary, bool)
        or not 1 <= primary <= 99 or not 1 <= secondary <= 99
    ):
        raise ValueError("Attendance targets must be whole percentages between 1 and 99.")
    if secondary >= primary:
        raise ValueError("The secondary target must be lower than the primary target.")
    connection.execute('SAVEPOINT set_attendance_targets_atomic')
    try:
        connection.execute(
            """INSERT INTO app_settings(setting_key, setting_value, updated_at)
               VALUES ('attendance_primary_target', ?, CURRENT_TIMESTAMP)
               ON CONFLICT(setting_key) DO UPDATE SET
                 setting_value = excluded.setting_value,
                 updated_at = CURRENT_TIMESTAMP""",
            (str(primary),),
        )
        connection.execute(
            """INSERT INTO app_settings(setting_key, setting_value, updated_at)
               VALUES ('attendance_secondary_target', ?, CURRENT_TIMESTAMP)
               ON CONFLICT(setting_key) DO UPDATE SET
                 setting_value = excluded.setting_value,
                 updated_at = CURRENT_TIMESTAMP""",
            (str(secondary),),
        )
        connection.execute('RELEASE SAVEPOINT set_attendance_targets_atomic')
    except Exception:
        connection.execute('ROLLBACK TO SAVEPOINT set_attendance_targets_atomic')
        connection.execute('RELEASE SAVEPOINT set_attendance_targets_atomic')
        raise
    return primary, secondary
