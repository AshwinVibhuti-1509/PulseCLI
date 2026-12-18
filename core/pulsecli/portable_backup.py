"""Versioned, bounded portable ZIP backups using PulseCLI's SQLite recovery engine."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from pulsecli import __version__
from pulsecli.attendance import attendance_data_quality
from pulsecli.database import (
    LATEST_SCHEMA_VERSION,
    PulseDatabaseError,
    _assert_single_link_database_file,
    _validate_database_file,
    backup_database,
    get_readonly_connection,
    resolve_db_path,
    restore_database,
)
from pulsecli.export import publish_file_atomically, _validate_output_destination
from pulsecli.study import study_data_quality

PORTABLE_FORMAT = "pulsecli.portable-backup"
PORTABLE_FORMAT_VERSION = 1
DATABASE_MEMBER = "database.sqlite3"
MANIFEST_MEMBER = "manifest.json"
MAX_DATABASE_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
MAX_PACKAGE_BYTES = 272 * 1024 * 1024
_COPY_CHUNK = 1024 * 1024
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_UTC_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")
_ALLOWED_MANIFEST_KEYS = {
    "format", "format_version", "application_version", "schema_version",
    "created_at_utc", "database", "table_counts", "data_quality_counts",
    "compatibility_notes",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Manifest contains duplicate JSON key {key!r}.")
        result[key] = value
    return result


def _validate_manifest(manifest: Any) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        raise ValueError("Portable backup manifest must be a JSON object.")
    unknown = set(manifest) - _ALLOWED_MANIFEST_KEYS
    required = {"format", "format_version", "application_version", "schema_version", "created_at_utc", "database"}
    missing = required - set(manifest)
    if unknown:
        raise ValueError("Portable backup manifest contains unsupported fields: " + ", ".join(sorted(unknown)))
    if missing:
        raise ValueError("Portable backup manifest is missing fields: " + ", ".join(sorted(missing)))
    if manifest.get("format") != PORTABLE_FORMAT:
        raise ValueError("Unsupported portable backup format identifier.")
    if type(manifest.get("format_version")) is not int or manifest["format_version"] != PORTABLE_FORMAT_VERSION:
        raise ValueError(f"Unsupported portable backup format version: {manifest.get('format_version')!r}.")
    if not isinstance(manifest.get("application_version"), str) or not manifest["application_version"].strip():
        raise ValueError("Manifest application_version must be a non-empty string.")
    schema = manifest.get("schema_version")
    if type(schema) is not int or schema < 0:
        raise ValueError("Manifest schema_version must be a non-negative integer.")
    stamp = manifest.get("created_at_utc")
    if not isinstance(stamp, str) or not _UTC_PATTERN.fullmatch(stamp):
        raise ValueError("Manifest created_at_utc must be an unambiguous UTC timestamp ending in Z.")
    try:
        parsed = datetime.fromisoformat(stamp[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError("Manifest created_at_utc is not a valid UTC timestamp.") from exc
    if parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError("Manifest created_at_utc must use UTC.")

    database = manifest.get("database")
    if not isinstance(database, dict) or set(database) != {"filename", "size_bytes", "sha256"}:
        raise ValueError("Manifest database object must contain exactly filename, size_bytes and sha256.")
    if database.get("filename") != DATABASE_MEMBER:
        raise ValueError(f"Manifest database.filename must be exactly {DATABASE_MEMBER!r}.")
    size = database.get("size_bytes")
    if type(size) is not int or not 1 <= size <= MAX_DATABASE_BYTES:
        raise ValueError(f"Manifest database.size_bytes must be between 1 and {MAX_DATABASE_BYTES}.")
    digest = database.get("sha256")
    if not isinstance(digest, str) or not _SHA256_PATTERN.fullmatch(digest):
        raise ValueError("Manifest database.sha256 must be a lowercase 64-character SHA-256 digest.")

    for key in ("table_counts", "data_quality_counts"):
        if key in manifest:
            value = manifest[key]
            if not isinstance(value, dict) or any(
                not isinstance(name, str) or type(count) is not int or count < 0
                for name, count in value.items()
            ):
                raise ValueError(f"Manifest {key} must map names to non-negative integer counts.")
    if "compatibility_notes" in manifest and (
        not isinstance(manifest["compatibility_notes"], list)
        or any(not isinstance(item, str) for item in manifest["compatibility_notes"])
    ):
        raise ValueError("Manifest compatibility_notes must be an array of strings.")
    return manifest


def _inspect_zip_directory(archive: zipfile.ZipFile, package_size: int) -> dict[str, zipfile.ZipInfo]:
    if package_size > MAX_PACKAGE_BYTES:
        raise ValueError(f"Portable backup exceeds the {MAX_PACKAGE_BYTES}-byte package limit.")
    infos = archive.infolist()
    names = [item.filename for item in infos]
    if len(infos) != 2 or len(set(names)) != len(names) or set(names) != {MANIFEST_MEMBER, DATABASE_MEMBER}:
        raise ValueError("Portable backup must contain exactly manifest.json and database.sqlite3, once each.")
    result: dict[str, zipfile.ZipInfo] = {}
    for info in infos:
        name = info.filename
        if name.startswith(("/", "\\")) or ".." in Path(name).parts or "\\" in name:
            raise ValueError(f"Portable backup contains an unsafe member path: {name!r}.")
        if info.is_dir():
            raise ValueError("Portable backup does not permit directory entries.")
        if info.flag_bits & (0x1 | 0x40 | 0x2000):
            raise ValueError("Encrypted ZIP members are not supported.")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError(f"Unsupported ZIP compression method for {name!r}.")
        mode = (info.external_attr >> 16) & 0xFFFF
        if info.create_system == 3:
            file_type = stat.S_IFMT(mode)
            if file_type not in (0, stat.S_IFREG) or stat.S_ISLNK(mode):
                raise ValueError("Only regular-file ZIP members are supported.")
            if mode & 0o111:
                raise ValueError("Executable ZIP members are not supported.")
        elif info.external_attr & 0x0400:
            # DOS FILE_ATTRIBUTE_REPARSE_POINT (e.g. an NTFS symlink).
            raise ValueError("Reparse-point ZIP members are not supported.")
        limit = MAX_MANIFEST_BYTES if name == MANIFEST_MEMBER else MAX_DATABASE_BYTES
        if info.file_size < 0 or info.file_size > limit:
            raise ValueError(f"Portable backup member {name!r} exceeds its uncompressed size limit.")
        result[name] = info
    return result


def _stream_member_to_file(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    destination: Path,
    *,
    maximum: int,
) -> tuple[int, str]:
    total = 0
    digest = hashlib.sha256()
    with archive.open(info, "r") as source, destination.open("xb") as target:
        while True:
            chunk = source.read(_COPY_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > maximum:
                raise ValueError(f"Portable backup member {info.filename!r} exceeds its streaming size limit.")
            digest.update(chunk)
            target.write(chunk)
        target.flush()
        os.fsync(target.fileno())
    return total, digest.hexdigest()


@contextmanager
def _stage_package(path: Path | str) -> Iterator[
    tuple[Path, dict[str, Any], int, int, str, dict[str, int], dict[str, int]]
]:
    package = Path(path).expanduser()
    if package.is_symlink() or not package.is_file():
        raise ValueError("Portable backup must be an existing regular non-symlink file.")
    _assert_single_link_database_file(package, "Portable backup package")
    package_size = package.stat().st_size
    if package_size > MAX_PACKAGE_BYTES:
        raise ValueError(f"Portable backup exceeds the {MAX_PACKAGE_BYTES}-byte package limit.")
    with tempfile.TemporaryDirectory(prefix="pulsecli-portable-inspect-") as raw_temp:
        root = Path(raw_temp)
        staged = root / DATABASE_MEMBER
        try:
            with zipfile.ZipFile(package, "r") as archive:
                members = _inspect_zip_directory(archive, package_size)
                manifest_info = members[MANIFEST_MEMBER]
                with archive.open(manifest_info, "r") as source:
                    raw_manifest = source.read(MAX_MANIFEST_BYTES + 1)
                if len(raw_manifest) > MAX_MANIFEST_BYTES:
                    raise ValueError("Portable backup manifest exceeds the 64 KiB limit.")
                try:
                    manifest = _validate_manifest(json.loads(
                        raw_manifest.decode("utf-8"), object_pairs_hook=_reject_duplicate_json_keys
                    ))
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                    raise ValueError(f"Portable backup manifest is invalid: {exc}") from exc
                actual_size, actual_hash = _stream_member_to_file(
                    archive, members[DATABASE_MEMBER], staged, maximum=MAX_DATABASE_BYTES
                )
        except zipfile.BadZipFile as exc:
            raise ValueError(f"Portable backup ZIP is corrupt or truncated: {exc}") from exc
        except (OSError, RuntimeError, EOFError, zlib.error, NotImplementedError) as exc:
            raise ValueError(f"Portable backup could not be safely read: {exc}") from exc

        database = manifest["database"]
        if actual_size != database["size_bytes"]:
            raise ValueError("Portable backup database size does not match its manifest.")
        if actual_hash != database["sha256"]:
            raise ValueError("Portable backup database SHA-256 does not match its manifest.")
        actual_schema = _validate_database_file(staged)
        if actual_schema != manifest["schema_version"]:
            raise ValueError("Portable backup schema_version does not match the actual SQLite database.")
        # Validate static manifest claims once in the shared staging path so
        # inspect, preview and restore apply all accept exactly the same package.
        source_counts, source_quality = _counts_for_database(staged)
        if "table_counts" in manifest and manifest["table_counts"] != source_counts:
            raise ValueError("Portable backup manifest table_counts do not match the staged database.")
        yield root, manifest, actual_schema, actual_size, actual_hash, source_counts, source_quality


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_COPY_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _counts_for_database(path: Path) -> tuple[dict[str, int], dict[str, int]]:
    """Recompute static table counts and available date-relative quality counts.

    Current attendance-link trust classifications require schema-v5
    ``scheduled_sessions.identity_conflict``.  Older source snapshots are
    counted from their actual tables, but unsupported attendance quality is
    omitted rather than queried or represented as zero.  A compatibility
    preview is migrated through the recovery engine and receives full
    current-schema quality counts separately.
    """
    table_counts: dict[str, int] = {}
    quality_counts: dict[str, int] = {}
    with get_readonly_connection(path) as connection:
        schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        tables = [str(row[0]) for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()]
        for table in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            table_counts[table] = int(connection.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
        # The current trust model depends on schema-v5 identity_conflict.
        # Schema v4 has scheduled_session_id but does not have that column;
        # querying attendance_data_quality() against it raises SQLite errors
        # and would falsely imply that source quality was assessed.  Historical
        # snapshots retain exact static table counts, while the staged migrated
        # preview is assessed separately below.
        if schema_version >= 5 and "attendance" in tables and "scheduled_sessions" in tables:
            quality = attendance_data_quality(connection)
            for key in (
                "unresolved_legacy_ids", "malformed_ids", "future_ids", "out_of_semester_ids",
                "ambiguous_linked_attendance_ids", "inconsistent_linked_attendance_ids",
            ):
                quality_counts[f"attendance.{key}"] = len(quality.get(key, []))
        study_columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(study_sessions)")} if "study_sessions" in tables else set()
        if {"entry_method", "session_date", "started_at", "ended_at"}.issubset(study_columns):
            study_quality = study_data_quality(connection)
            for key in ("invalid_ids", "future_ids", "future_timestamp_ids"):
                quality_counts[f"study.{key}"] = len(study_quality.get(key, []))
    return table_counts, quality_counts


def _preview_migration(staged_database: Path, root: Path) -> tuple[int, dict[str, int], dict[str, int]]:
    preview_target = root / "compatibility-preview.sqlite3"
    restore_database(staged_database, preview_target, keep_current=False)
    resulting_schema = _validate_database_file(preview_target)
    table_counts, quality_counts = _counts_for_database(preview_target)
    return resulting_schema, table_counts, quality_counts


def inspect_portable_backup(path: Path | str, *, include_record_details: bool = False) -> dict[str, Any]:
    """Validate/stage a package and probe compatibility through the real restore engine."""
    with _stage_package(path) as (root, manifest, source_schema, size, digest, source_counts, source_quality):
        staged = root / DATABASE_MEMBER
        manifest_quality_matches = (
            manifest["data_quality_counts"] == source_quality
            if "data_quality_counts" in manifest else None
        )
        resulting_schema, resulting_counts, resulting_quality = _preview_migration(staged, root)
        result: dict[str, Any] = {
            "valid": True,
            "format": PORTABLE_FORMAT,
            "format_version": PORTABLE_FORMAT_VERSION,
            "application_version_claim": manifest["application_version"],
            "source_schema_version": source_schema,
            "resulting_schema_version": resulting_schema,
            "migration_required": source_schema < resulting_schema,
            "database_size_bytes": size,
            "database_sha256": digest,
            "table_counts": source_counts,
            "data_quality_counts": source_quality,
            "source_attendance_quality_available": source_schema >= 5,
            "resulting_attendance_quality_available": resulting_schema >= 5,
            "manifest_data_quality_counts_match": manifest_quality_matches,
            "resulting_table_counts": resulting_counts,
            "resulting_data_quality_counts": resulting_quality,
            "encrypted": False,
            "manifest": manifest,
        }
        if include_record_details:
            from pulsecli.attendance import attendance_data_quality
            from pulsecli.study import study_data_quality
            with get_readonly_connection(root / "compatibility-preview.sqlite3") as connection:
                result["attendance_review"] = attendance_data_quality(connection)
                result["study_review"] = study_data_quality(connection)
        return result


def create_portable_backup(
    source_database: Path | str,
    destination: Path | str,
    *,
    overwrite: bool = False,
) -> Path:
    """Create a two-member portable package from the existing SQLite backup API."""
    source = resolve_db_path(source_database).resolve()
    target = _validate_output_destination(destination, source, overwrite=overwrite)
    if target.suffix.casefold() != ".pulsebackup":
        raise ValueError("Portable backup destinations must use the .pulsebackup extension.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pulsecli-portable-create-") as raw_temp:
        root = Path(raw_temp)
        snapshot = root / DATABASE_MEMBER
        backup_database(source, snapshot, overwrite=False)
        source_schema = _validate_database_file(snapshot)
        size = snapshot.stat().st_size
        if size > MAX_DATABASE_BYTES:
            raise ValueError(f"SQLite snapshot exceeds the {MAX_DATABASE_BYTES}-byte portable database limit.")
        # Probe through the same migration/recovery path used for restore and
        # derive informational counts from the compatible staged image.
        resulting_schema, _, _ = _preview_migration(snapshot, root)
        # Manifest counts describe the actual packaged snapshot, not its
        # temporarily migrated compatibility-preview copy.
        table_counts, quality_counts = _counts_for_database(snapshot)
        database_hash = _sha256_file(snapshot)
        manifest = {
            "format": PORTABLE_FORMAT,
            "format_version": PORTABLE_FORMAT_VERSION,
            "application_version": __version__,
            "schema_version": source_schema,
            "created_at_utc": _utc_now(),
            "database": {
                "filename": DATABASE_MEMBER,
                "size_bytes": size,
                "sha256": database_hash,
            },
            "table_counts": table_counts,
            "data_quality_counts": quality_counts,
            "compatibility_notes": [
                "Static table_counts are recomputed and must match the snapshot during inspection and restore.",
                "Data-quality counts are informational and recomputed during inspection; date-relative classifications can change over time.",
                *(["Source-schema attendance trust metrics are unavailable before schema v5 and are omitted, not represented as zero; the migrated compatibility preview reports current-schema quality separately."] if source_schema < 5 else []),
                f"Supported restore staging produced schema version {resulting_schema}.",
                "The package is unencrypted; SHA-256 is an integrity check, not a digital signature.",
            ],
        }
        manifest_bytes = _json_bytes(manifest)
        if len(manifest_bytes) > MAX_MANIFEST_BYTES:
            raise ValueError("Generated portable backup manifest exceeds the 64 KiB limit.")

        fd, raw_package = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        os.close(fd)
        temporary_package = Path(raw_package)
        try:
            with zipfile.ZipFile(temporary_package, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                archive.writestr(MANIFEST_MEMBER, manifest_bytes)
                archive.write(snapshot, arcname=DATABASE_MEMBER, compress_type=zipfile.ZIP_DEFLATED)
            if temporary_package.stat().st_size > MAX_PACKAGE_BYTES:
                raise ValueError(f"Generated portable package exceeds the {MAX_PACKAGE_BYTES}-byte package limit.")
            inspect_portable_backup(temporary_package)
            return publish_file_atomically(
                temporary_package, target, source, overwrite=overwrite
            )
        except Exception:
            temporary_package.unlink(missing_ok=True)
            raise


def restore_portable_backup(
    package_path: Path | str,
    destination_database: Path | str,
    *,
    confirm: bool = False,
    keep_current: bool = True,
) -> tuple[Path, Path | None, dict[str, Any]]:
    """Revalidate a portable archive and delegate apply to restore_database."""
    if confirm is not True:
        raise ValueError("Portable restore requires explicit confirmation (pass confirm=True / CLI --confirm).")
    destination = resolve_db_path(destination_database).resolve()
    package = Path(package_path).expanduser()
    _validate_output_destination(package, destination, overwrite=True)
    with _stage_package(package) as (root, manifest, source_schema, size, digest, _source_counts, _source_quality):
        staged = root / DATABASE_MEMBER
        restored, safety_copy = restore_database(staged, destination, keep_current=keep_current)
        resulting_schema = _validate_database_file(restored)
        details = {
            "source_schema_version": source_schema,
            "resulting_schema_version": resulting_schema,
            "migration_applied": resulting_schema > source_schema,
            "database_size_bytes": size,
            "database_sha256": digest,
            "manifest": manifest,
        }
        return restored, safety_copy, details
