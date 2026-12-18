# PulseCLI Portable Backup Format

**Status:** Updated for PulseCLI `1.3.0.dev2`  
**Format identifier:** `pulsecli.portable-backup`  
**Format version:** `1`  
**Database schema:** current schema `5`

A `.pulsebackup` file is a local, unencrypted ZIP package containing a verified SQLite snapshot. It is a recovery package, unlike CSV/JSON analytics exports. It is not digitally signed. SHA-256 detects accidental corruption and content mismatch; it does not prove authenticity or identify the creator.

## 1. Exact container contract

The ZIP must contain exactly two regular-file members, once each:

1. `manifest.json`
2. `database.sqlite3`

No directory entries or other files are accepted. Creation writes the manifest first and the database second. Inspection validates the names and uniqueness, not a security-sensitive ordering assumption.

The database member filename is exactly `database.sqlite3`. It is produced through PulseCLI's existing `backup_database` SQLite backup API. The package code does not implement another table-copy or SQLite recovery engine.

## 2. Manifest version 1

The manifest is UTF-8 JSON, capped at 64 KiB. Duplicate JSON object keys are rejected. The current writer emits deterministic key ordering and indentation.

Required fields:

| Field | Type | Validation |
|---|---|---|
| `format` | string | Exactly `pulsecli.portable-backup` |
| `format_version` | integer | Exactly `1`; boolean values are rejected |
| `application_version` | string | Non-empty informational application-version claim |
| `schema_version` | non-negative integer | Must equal the actual staged SQLite `PRAGMA user_version`; `0` is supported only for a valid original legacy v1 layout accepted by the canonical recovery validator |
| `created_at_utc` | string | Valid UTC timestamp with seconds, optional fractional seconds, and terminal `Z` |
| `database` | object | Contains exactly `filename`, `size_bytes`, `sha256` |
| `database.filename` | string | Exactly `database.sqlite3` |
| `database.size_bytes` | integer | Positive, no greater than 268,435,456 bytes (256 MiB) |
| `database.sha256` | string | Canonical lowercase 64-character hexadecimal SHA-256 digest |

Optional informational fields:

| Field | Type | Meaning |
|---|---|---|
| `table_counts` | object | Table name to non-negative integer row count |
| `data_quality_counts` | object | Data-quality label to non-negative integer count |
| `compatibility_notes` | array of strings | Informational compatibility and privacy notes |

Unknown manifest fields are rejected in format version 1. The schema version is a non-negative whole integer; booleans, fractional values and negative values are rejected. Schema zero is not an uninitialized-database escape hatch: the actual file must pass the existing strict legacy-v1 schema validator, including its expected tables, columns and constraints. Empty databases and arbitrary schema-zero SQLite files are rejected. A valid schema-zero snapshot is staged through the existing migration/recovery engine and previews/restores to the current supported schema without changing the source database or package.

The application-version string, table counts and quality counts are claims, not proof of database integrity. Inspection, restore preview and restore apply share one staged validation path. It recomputes actual database size, checksum, schema version and static table counts; if supplied `table_counts` disagree, all three operations reject the package before changing a destination. `table_counts` may be omitted. Static table counts are therefore consistency-checked metadata, while date-relative data-quality classifications remain informational: the inspector recomputes them and reports whether optional manifest quality counts still match rather than treating stale counts as database corruption.
Historical-schema quality metadata is schema-aware. The current attendance-link trust report requires the schema-v5 `scheduled_sessions.identity_conflict` column. For source snapshots at schema v0–v4, portable creation does not run the current attendance-quality query against the older layout. Attendance quality keys are omitted rather than written as zero counts; other quality fields are included only when their source columns and validators are supported. The manifest compatibility notes identify this limitation. During inspection/preview, the staged snapshot is migrated through the existing recovery engine and current schema-v5 quality is recomputed from that migrated preview. The inspection result distinguishes source attendance-quality availability from resulting migrated attendance-quality availability. This does not modify the original source database or package.

## 3. Hard limits

| Item | Limit |
|---|---:|
| Uncompressed manifest | 65,536 bytes (64 KiB) |
| Uncompressed SQLite database | 268,435,456 bytes (256 MiB) |
| Complete `.pulsebackup` file | 285,212,672 bytes (272 MiB) |

The inspector checks ZIP directory declarations before reading and enforces actual uncompressed content limits while streaming each member. It does not trust central-directory sizes or manifest sizes alone. Database hashing and extraction use bounded chunks; the whole database is not loaded into memory.

## 4. ZIP and path safety

The inspector rejects:

- corrupt or truncated ZIP containers;
- missing, duplicate, or unexpected members;
- absolute member names, path traversal, backslashes and directory members;
- symbolic links, reparse points, special files, and executable members;
- encrypted members;
- compression methods other than ZIP_STORED and ZIP_DEFLATED;
- members exceeding their uncompressed limits;
- malformed UTF-8/JSON or duplicate manifest keys;
- missing, unknown, or incorrectly typed manifest fields;
- unsupported format versions;
- invalid hashes, size mismatches, schema-version mismatches, and unsupported SQLite database schemas.

The implementation streams the expected database member into a private temporary directory. It never calls `extractall` on an untrusted package and never executes SQL from the portable backup to establish schema trust. It delegates staged SQLite verification to the existing version-aware PulseCLI recovery validator.

## 5. Package creation

`pulse portable-backup create PATH.pulsebackup [--overwrite]`:

1. Resolves and protects the active database and destination using existing path-alias, hard-link and reserved-sidecar protections. Publication acquires the existing canonical source/destination path locks in deterministic order, rejects same-thread replacement of a live database connection, and revalidates destination identity/content while the locks are held. Recognizable SQLite database content is protected regardless of its suffix; common database suffixes also receive conservative protection for damaged/truncated database-like files.
2. Calls the existing `backup_database` API into a private temporary directory.
3. Validates the SQLite snapshot using the canonical recovery validator.
4. Enforces the 256 MiB database limit.
5. Reuses the restore engine on an isolated temporary destination to determine whether the package can be staged through supported migrations.
6. Recomputes source table counts and data-quality counts.
7. Calculates SHA-256 incrementally from the snapshot file.
8. Creates the manifest and exact two-member ZIP container.
9. Re-inspects the completed package.
10. Publishes the verified file atomically to the requested destination.

The source academic database is not modified. The package is published only after successful validation. Existing destinations are refused unless `--overwrite` is explicitly supplied. Even with overwrite, recognizable SQLite databases and database-like files are never eligible for replacement. Ordinary non-database export/package files may be replaced only after successful construction and validation. The publication model coordinates cooperating PulseCLI processes on supported local filesystems; programs that ignore PulseCLI locks and network filesystems are outside the guarantee.

## 6. Inspection and restore preview

`pulse portable-backup inspect PACKAGE.pulsebackup [--details]` and `pulse portable-backup restore-preview PACKAGE.pulsebackup [--details]` validate the container/manifest, stream and hash the database, and stage it through the actual restore/migration engine on a temporary destination.

The report includes actual source schema, resulting supported schema, whether staged migration is required, database size and SHA-256, actual source table counts, resulting table counts, and recomputed data-quality counts. `--details` may expose stable attendance/study quality IDs but does not dump personal note/topic contents.

Inspection does not change the source package or active destination database. Static table-count consistency is checked before the compatibility preview. Optional date-relative quality counts remain informational and may become stale. The preview is advisory: restore apply independently opens, stages and validates the package again; it does not rely on a previous preview for authorization.

## 7. Restore apply

`pulse portable-backup restore PACKAGE.pulsebackup --confirm` revalidates the package and delegates apply to the existing `restore_database` API. It reuses existing destination locks, hard-link and sidecar protections, canonical schema/domain validation, staged migration handling, pre-restore safety backup and atomic replacement guarantees.

The active database is replaced only after the source package has passed validation and the recovery engine succeeds. A pre-restore safety copy path is reported when an existing database is replaced. The portable package itself is never modified. SQLite WAL/SHM/journal sidecars are not manually deleted. The confirmation flag is required even when the destination database does not yet exist; this is an intentionally explicit restore action.

## 8. CLI compatibility decision

The existing `pulse backup PATH` command is a released positional-destination interface and is preserved without modification. Typer cannot unambiguously add a nested `portable` subcommand under that existing command without changing its parsing behavior. The smallest compatible alternative is the root group:

```text
pulse portable-backup create PATH.pulsebackup
pulse portable-backup inspect PATH.pulsebackup
pulse portable-backup restore-preview PATH.pulsebackup
pulse portable-backup restore PATH.pulsebackup --confirm
```

The legacy `pulse backup PATH` and `pulse restore SOURCE` commands remain available.

## 9. Security, privacy and limitations

Portable backups are **not encrypted** and are not signed. Keep them in a location protected by the operating system and do not send them to untrusted recipients. Do not assume SHA-256 proves who created a package. The format v1 reader is deliberately strict about allowed fields and members. No remote services, keys, external executables, or additional dependencies are used.

The current implementation supports local filesystems under PulseCLI's established operation-lock assumptions. Native Windows/macOS and network-filesystem behavior must be verified separately. The 256 MiB database and 272 MiB package limits are explicit v1 constraints.
