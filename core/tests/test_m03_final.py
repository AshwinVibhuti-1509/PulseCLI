"""P-043 regressions for populated historical schema-v4 portable backups."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path

from pulsecli.attendance import attendance_data_quality
from pulsecli.database import (
    MIGRATION_NAMES,
    _connect,
    _migration_1,
    _migration_2,
    _migration_3,
    _migration_4,
    _validate_database_file,
    get_readonly_connection,
    restore_database,
)
from pulsecli.normalization import normalize_name
from pulsecli.cli import app
from typer.testing import CliRunner
from pulsecli.portable_backup import (
    DATABASE_MEMBER,
    MANIFEST_MEMBER,
    create_portable_backup,
    inspect_portable_backup,
    restore_portable_backup,
)


class PopulatedSchemaV4PortableTests(unittest.TestCase):
    """Exercise v4 linked records through the existing v4->v5 recovery path."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="pulsecli-p043-v4-")
        self.root = Path(self.temporary.name)
        self.source = self.root / "historical-v4-linked-duplicates.db"
        self._create_v4_database(self.source, include_duplicate=True)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _create_v4_database(self, path: Path, *, include_duplicate: bool) -> None:
        day = date.today() - timedelta(days=2)
        connection = _connect(path)
        try:
            connection.execute("BEGIN")
            connection.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
                "name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            for version, migration in enumerate(
                (_migration_1, _migration_2, _migration_3, _migration_4), start=1
            ):
                migration(connection)
                connection.execute(
                    "INSERT INTO schema_migrations(version,name) VALUES (?,?)",
                    (version, MIGRATION_NAMES[version]),
                )
                connection.execute(f"PRAGMA user_version={version}")

            semester_start = (day - timedelta(days=10)).isoformat()
            semester_end = (day + timedelta(days=20)).isoformat()
            semester_id = int(connection.execute(
                "INSERT INTO semesters(name,starts_on,ends_on,is_current) "
                "VALUES (?,?,?,1)",
                ("Historical Linked Semester", semester_start, semester_end),
            ).lastrowid)
            subject_id = int(connection.execute(
                "INSERT INTO subjects(name,name_key,code,semester_id) VALUES (?,?,?,?)",
                ("Historical Mathematics", normalize_name("Historical Mathematics"), "HMATH", semester_id),
            ).lastrowid)
            rule_id = int(connection.execute(
                """INSERT INTO timetable_rules
                   (semester_id,subject_id,weekday,starts_at,ends_at,kind,active_from,active_through)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (semester_id, subject_id, day.isoweekday(), "09:00", "10:00", "class",
                 day.isoformat(), semester_end),
            ).lastrowid)
            recurring_id = int(connection.execute(
                """INSERT INTO scheduled_sessions
                   (rule_id,recurrence_date,semester_id,subject_id,kind,scheduled_on,
                    starts_at,ends_at,origin,status)
                   VALUES (?,?,?,?,?,?,?,?, 'recurring','scheduled')""",
                (rule_id, day.isoformat(), semester_id, subject_id, "class", day.isoformat(),
                 "09:00", "10:00"),
            ).lastrowid)
            occurrence_ids = [recurring_id]
            if include_duplicate:
                additional_id = int(connection.execute(
                    """INSERT INTO scheduled_sessions
                       (semester_id,subject_id,kind,scheduled_on,starts_at,ends_at,origin,status)
                       VALUES (?,?,?,?,?,?,'additional','scheduled')""",
                    (semester_id, subject_id, "class", day.isoformat(), "09:00", "10:00"),
                ).lastrowid)
                occurrence_ids.append(additional_id)

            for number, occurrence_id in enumerate(occurrence_ids, start=1):
                connection.execute(
                    """INSERT INTO attendance
                       (subject_id,semester_id,kind,status,occurred_on,note,session_number,scheduled_session_id)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (subject_id, semester_id, "class", "attended" if number == 1 else "skipped",
                     day.isoformat(), f"historical linked row {number}", number, occurrence_id),
                )
            connection.execute("PRAGMA user_version=4")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        self.assertEqual(_validate_database_file(path), 4)

    @staticmethod
    def _snapshot_rows(path: Path) -> tuple[list[tuple], list[tuple]]:
        with get_readonly_connection(path) as connection:
            scheduled = [tuple(row) for row in connection.execute(
                """SELECT id,rule_id,recurrence_date,semester_id,subject_id,kind,scheduled_on,
                          starts_at,ends_at,origin,status,replaces_session_id,identity_conflict
                   FROM scheduled_sessions ORDER BY id"""
            )]
            attendance = [tuple(row) for row in connection.execute(
                """SELECT id,subject_id,semester_id,kind,status,occurred_on,note,session_number,
                          scheduled_session_id FROM attendance ORDER BY id"""
            )]
        return scheduled, attendance

    def test_create_inspect_preview_and_restore_populated_v4_with_duplicate_link_quarantine(self) -> None:
        source_before = self._sha256(self.source)
        package = self.root / "historical-v4.pulsebackup"
        create_portable_backup(self.source, package)
        package_before = self._sha256(package)

        with zipfile.ZipFile(package, "r") as archive:
            self.assertEqual(set(archive.namelist()), {MANIFEST_MEMBER, DATABASE_MEMBER})
            manifest = json.loads(archive.read(MANIFEST_MEMBER))
        self.assertEqual(manifest["schema_version"], 4)
        self.assertNotIn(
            "attendance.ambiguous_linked_attendance_ids",
            manifest.get("data_quality_counts", {}),
        )
        self.assertTrue(any(
            "unavailable before schema v5" in note for note in manifest.get("compatibility_notes", [])
        ))

        inspected = inspect_portable_backup(package)
        self.assertEqual(inspected["source_schema_version"], 4)
        self.assertEqual(inspected["resulting_schema_version"], 5)
        self.assertTrue(inspected["migration_required"])
        self.assertFalse(inspected["source_attendance_quality_available"])
        self.assertTrue(inspected["resulting_attendance_quality_available"])
        self.assertEqual(
            inspected["resulting_data_quality_counts"]["attendance.ambiguous_linked_attendance_ids"],
            2,
        )
        cli = CliRunner().invoke(app, [
            "--db", str(self.root / "inspection-does-not-open-a-database.db"),
            "portable-backup", "inspect", str(package),
        ])
        self.assertEqual(cli.exit_code, 0, cli.output)
        self.assertIn("Source-schema attendance quality is unavailable", cli.output)
        self.assertIn("staged compatibility preview", cli.output)
        self.assertFalse((self.root / "inspection-does-not-open-a-database.db").exists())
        detailed = inspect_portable_backup(package, include_record_details=True)
        self.assertEqual(detailed["attendance_review"]["ambiguous_linked_attendance_ids"], [1, 2])
        self.assertEqual(detailed["attendance_review"]["ambiguous_linked_occurrence_ids"], [1, 2])

        raw_restore = self.root / "raw-recovery.db"
        restore_database(self.source, raw_restore, keep_current=False)
        portable_restore = self.root / "portable-recovery.db"
        restored, safety_copy, details = restore_portable_backup(
            package, portable_restore, confirm=True
        )
        self.assertEqual(restored, portable_restore.resolve())
        self.assertIsNone(safety_copy)
        self.assertEqual(details["source_schema_version"], 4)
        self.assertEqual(details["resulting_schema_version"], 5)
        self.assertEqual(_validate_database_file(raw_restore), 5)
        self.assertEqual(_validate_database_file(portable_restore), 5)
        self.assertEqual(self._snapshot_rows(raw_restore), self._snapshot_rows(portable_restore))

        for restored_path in (raw_restore, portable_restore):
            with get_readonly_connection(restored_path) as connection:
                quality = attendance_data_quality(connection)
                self.assertEqual(quality["ambiguous_linked_attendance_ids"], [1, 2])
                self.assertEqual(quality["ambiguous_linked_occurrence_ids"], [1, 2])
                self.assertEqual(
                    [tuple(row) for row in connection.execute(
                        "SELECT id,identity_conflict FROM scheduled_sessions ORDER BY id"
                    )],
                    [(1, 1), (2, 1)],
                )

        self.assertEqual(self._sha256(self.source), source_before)
        self.assertEqual(self._sha256(package), package_before)

    def test_independently_assembled_v4_package_without_quality_claims_is_accepted(self) -> None:
        from pulsecli.database import backup_database, _validate_database_file, get_readonly_connection

        snapshot = self.root / "independent-v4-snapshot.sqlite3"
        backup_database(self.source, snapshot, overwrite=False)
        self.assertEqual(_validate_database_file(snapshot), 4)
        with get_readonly_connection(snapshot) as connection:
            tables = [str(row[0]) for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )]
            # Count using identifier quoting, not values from the manifest.
            table_counts = {}
            for table in tables:
                quoted = '"' + table.replace('"', '""') + '"'
                table_counts[table] = int(connection.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])

        size = snapshot.stat().st_size
        import hashlib
        digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()
        manifest = {
            "format": "pulsecli.portable-backup",
            "format_version": 1,
            "application_version": "1.2.0.dev0",
            "schema_version": 4,
            "created_at_utc": "2026-12-04T00:00:00Z",
            "database": {"filename": DATABASE_MEMBER, "size_bytes": size, "sha256": digest},
            "table_counts": table_counts,
        }
        package = self.root / "independently-assembled-v4.pulsebackup"
        with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(MANIFEST_MEMBER, json.dumps(manifest, sort_keys=True))
            archive.write(snapshot, arcname=DATABASE_MEMBER)

        inspected = inspect_portable_backup(package)
        self.assertEqual(inspected["source_schema_version"], 4)
        self.assertEqual(inspected["resulting_schema_version"], 5)
        self.assertFalse(inspected["source_attendance_quality_available"])
        self.assertEqual(
            inspected["resulting_data_quality_counts"]["attendance.ambiguous_linked_attendance_ids"],
            2,
        )
        destination = self.root / "independently-restored.db"
        restore_portable_backup(package, destination, confirm=True)
        self.assertEqual(_validate_database_file(destination), 5)


if __name__ == "__main__":
    unittest.main()
