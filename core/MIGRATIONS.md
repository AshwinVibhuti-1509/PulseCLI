# PulseCLI SQLite Migration Guide — v1.3.0.dev2

This document describes the SQLite migration contract for PulseCLI 1.3.0.dev2 (PULSE-M03 final historical compatibility candidate). The current SQLite schema remains **version 5**. Migrations 4 and 5 are additive M02 migrations; PULSE-M03 introduces no migration 6 or other persistent schema change. All released migration functions 1–5 remain unchanged.

## Version markers and migration safety

PulseCLI uses two schema markers:

- `PRAGMA user_version` is the authoritative integer schema version.
- `schema_migrations` records each applied migration's version, name, and timestamp.

Migration functions 1, 2 and 3 are retained unchanged from their released implementations. Version 4 adds the M02 tables and nullable attendance link. Version 5 adds the physical occurrence identity guard and scope-specific coverage snapshot. Neither migration rewrites or replays released migrations.

Before changing an existing file-backed database with pending migrations, PulseCLI creates a verified SQLite backup next to that database. The backup name contains the source schema version, a timestamp, and a random suffix; a prior backup is never overwritten. The backup is checked with SQLite integrity and PulseCLI schema validation before it is retained.

All pending migrations are then applied together inside one `BEGIN IMMEDIATE` transaction. Schema changes, migration-ledger writes, and `PRAGMA user_version` updates commit together. If any migration or final schema validation fails, PulseCLI rolls back the transaction. The original file remains at its previous schema version and the pre-migration backup remains available. Simultaneous initializers serialize through SQLite's writer lock and re-check the schema after acquiring it.

`pulse db status` opens the existing file read-only and never migrates it. `pulse db migrate` and `pulse init` use the normal connection manager and apply pending migrations. A database whose version is newer than this release supports is rejected before schema writes.

## Version history

### Schema v1 — `initial_schema`

Introduced the original core tables:

- `subjects`
- `attendance`
- `study_sessions`

The initial v1.0.0 release used no `PRAGMA user_version` value for its deployed legacy database. PulseCLI recognizes that unversioned database only after validating the expected columns, declared types, primary keys, NOT NULL fields, subject uniqueness, attendance foreign key and actions, CHECK constraints, required indexes, and foreign-key integrity. It records a `legacy_v1_baseline` migration-ledger row as part of the atomic upgrade.

### Schema v2 — `academic_record_integrity` (released v1.1.0)

Adds the M01 academic organization and attendance policy features:

- `semesters` with name uniqueness, optional start/end dates, current-state validation, and a one-current-semester partial unique index.
- `subjects.code` and `subjects.semester_id`, with subject-code uniqueness and a semester foreign key.
- `attendance.semester_id` as the semester snapshot taken when each new event is logged.
- `app_settings` with primary and secondary attendance targets (defaults 85 and 75).
- Supporting subject/semester/attendance indexes and the migration ledger.

Existing subject, attendance, and study IDs and data are retained. Historical semester snapshots remain `NULL`; PulseCLI does not infer a semester from dates.

### Schema v3 — `record_identity_and_validation` (v1.1.1)

PULSE-M01-R1 adds:

- Nullable `attendance.session_number` for old unresolved rows and a CHECK requiring any assigned number to be a positive SQLite integer.
- A unique partial index on `(subject_id, occurred_on, kind, session_number)` when `session_number IS NOT NULL`, so resolved real-world sessions cannot be duplicated.
- `subjects.name_key` using NFKC normalization plus Unicode case folding, with an index for consistent matching.
- `study_sessions.topic_key` and `entry_method` (`timer`, `manual`, or `legacy`).
- Strict type/range CHECK constraints for new study durations, manual timestamp semantics, timer timestamps, and time ordering.
- An explicit `NOT NULL` primary key declaration for `app_settings.setting_key`, preserving settings while rebuilding the small settings table.
- Schema validation for primary keys, required columns/types, unique and partial indexes, foreign keys/actions, CHECK definitions, migration-ledger consistency, settings validity, and relevant record values.

Study rows from the v2 release are migrated as `legacy` so their IDs, duration, timestamps, date, creation time, and `sqlite_sequence` value are preserved. Old rows may be flagged as invalid/future by the quality report; migration does not silently delete them. Subject display names are retained. Their normalized name keys are calculated. If existing names collide under the new Unicode normalizer, migration preserves both subjects and their IDs, completes, and reports the ambiguity. Resolve it later by renaming a subject by stable ID; records are never merged automatically.

Attendance rows retain their IDs, timestamps, status, kind, notes, and semester snapshot. Because v1/v2 did not reliably record real-world daily session numbers, migrated attendance rows retain `session_number = NULL`; the release does not invent session identities or delete apparent duplicates.

### Schema v4 — `timetable_and_attendance_forecasting` (PULSE-M02)

Migration 4 adds the timetable and forecasting data model without rebuilding the `attendance` table:

- `timetable_rules`: recurring weekly rules keyed by semester, subject, ISO weekday, start/end time and class/lab kind; active dates are inclusive. A natural-key unique index rejects exact duplicate rules.
- `timetable_holidays`: semester-scoped full-day holidays, unique by `(semester_id, holiday_on)`.
- `scheduled_sessions`: materialized occurrences with stable integer IDs, recurring identity `(rule_id, recurrence_date)`, origin/status, and an optional unique replacement parent link. Recurrence identity is enforced by a partial unique index.
- `timetable_generation`: one row per semester with full covered date range, rules fingerprint and generation timestamp. This metadata is verified against expected recurrence dates rather than treated as sufficient by itself.
- `attendance.scheduled_session_id`: nullable foreign key to `scheduled_sessions(id)` with a unique partial index, allowing at most one attendance row per occurrence.

Indexes cover rule semester/weekday and subject/semester queries, holiday semester/date, scheduled-session semester/date/status and subject/kind/date, rule lookup, recurrence identity, and unique attendance links. The primary keys are AUTOINCREMENT integer IDs for rules, holidays and scheduled sessions; generation metadata uses semester ID as its primary key. Foreign keys use `RESTRICT` where deleting timetable history could otherwise break durable academic relationships.

All pre-existing attendance rows retain their IDs and values and receive `scheduled_session_id = NULL`. No historical attendance is linked or inferred. The new timetable tables are created empty; migration does not generate planned classes or completed attendance. Existing subject, semester, study, settings, session-number, snapshot and migration-ledger data are preserved.

The migration runs within the same atomic migration transaction and pre-migration backup protocol used by earlier versions. For recovery from an older backup, the source is validated without writes, copied to a staging file, migrated there through the current schema, revalidated, and only then used to replace the destination. The original backup file is left unchanged. Canonical v4 schema validation is followed by domain validation of dates, rule/semester relationships, occurrence origins, replacement links, holidays, attendance links and generation metadata.

Rule and scheduled-date strings are validated using strict Python calendar parsing at input and recovery boundaries; SQLite `date()` permissiveness is not relied upon. A full semester generation pass is transactional and repeatable. Forecast coverage checks use the semester bounds, a fingerprint of generation-affecting rule fields, and the complete expected recurrence-date set.


### Schema v5 — `forecast_integrity_and_scope_coverage` (PULSE-M02-R1)

Migration 5 extends the v4 timetable model without rebuilding `scheduled_sessions`, `timetable_generation`, or `attendance`:

- `scheduled_sessions.identity_conflict INTEGER NOT NULL DEFAULT 0 CHECK (typeof(identity_conflict)='integer' AND identity_conflict IN (0,1))` marks an active duplicate candidate group inherited from schema v4. All candidates in such a group are marked; no occurrence is deleted, merged, or renumbered.
- Partial unique index `idx_scheduled_sessions_active_identity` enforces uniqueness of `(semester_id, subject_id, kind, scheduled_on, starts_at, ends_at)` among active (`status='scheduled'`) rows with `identity_conflict=0`. Canceled rows are retained and do not reserve an active identity. Application creation, generation and rescheduling checks compare all origins before inserting.
- `timetable_generation.rules_snapshot TEXT` stores the canonical rule snapshot that produced the materialized schedule, in addition to the existing full-rule fingerprint. Forecast coverage compares snapshots only within the requested overall/subject/session-kind scope, and still enumerates expected recurrences to detect missing occurrences.

For v4 databases, migration 5 finds every duplicate active physical-session group and sets `identity_conflict=1` on every member. This is a preservation quarantine, not a resolution: rows retain their IDs and content, are excluded from forecast-eligible counts, and cause a data-review state. Explicit cancellation can resolve a candidate group; the remaining active row can then be dequarantined by the domain operation. Backup/restore validation requires duplicate candidate groups to be consistently quarantined and rejects partly marked groups.

The v4 rules fingerprint is sufficient to reconstruct the old generation's exact rule snapshot only when it still matches the current v4 rule set. If it does not match, the new snapshot remains NULL and relevant coverage is treated as stale until a deliberate full-semester generation refresh. The migration is atomic and retains the normal verified pre-migration backup protocol.

Schema v5 also applies semester-date integrity to newly recorded attendance and edits via domain validation, but it does not rewrite the attendance table or assign unknown historical semester membership. Existing rows outside their recorded dated semester are preserved and flagged by the quality and forecast layers; they are excluded from trusted semester counts until explicitly reconciled.

Forecast CLI commands require schema v5 through a coordinated read-only connection. They do not create a missing database or automatically migrate an older schema. Users must run `pulse init` or explicitly run `pulse db migrate` before forecasting. The read-only command may create the normal advisory `.pulsecli.lock` file for lock coordination; it does not modify the database file or academic records.

## Supported local filesystem model

Database operation locks and backup/restore coordination assume a local filesystem with reliable OS advisory locking and meaningful hard-link counts. Multiply hard-linked database files are rejected because path-based lock names cannot safely coordinate distinct hard-link aliases. External SQLite tools and older application versions do not participate in PulseCLI locking. Network filesystems and cloud-synchronized folders are not certified.

## Upgrade paths

Supported source states:

1. Original unversioned v1.0.0 database: validate its legacy layout, write the baseline marker, then apply migrations 2, 3, 4 and 5.
2. Released v1.1.0 database at schema v2: preserve migrations 1 and 2, then apply migrations 3, 4 and 5.
3. Released v1.1.4 database at schema v3: apply migrations 4 and 5.
4. PULSE-M02 v1.2.0.dev0 database at schema v4: apply migration 5.
5. New database: apply migrations 1, 2, 3, 4 and 5 in order.
6. Schema versions greater than 5 or incompatible lookalike files: reject without migration.

The automatic backup is created while the database-path operation lock is held, and that same lock remains held through the migration transaction. A manual backup is still recommended before installing an upgrade:

```bash
pulse --db "$HOME/.pulsecli/pulse.db" backup "$HOME/pulse-before-1.2.0-dev1.db"
pulse --db "$HOME/.pulsecli/pulse.db" db status
pulse --db "$HOME/.pulsecli/pulse.db" db migrate
pulse --db "$HOME/.pulsecli/pulse.db" db status
```

Use the same `--db` option (or the same `PULSECLI_DB` setting) for every command. On Windows PowerShell, replace the shell path syntax accordingly.

## Legacy data reconciliation

### Attendance session identity

Migrated rows remain `session_number = NULL`, shown in attendance history as `Legacy ?`. `pulse attendance report` identifies unresolved IDs and flags groups where multiple old records share a subject/date/kind. Verify the historical class or lab timetable/register, then assign unique positive values:

```bash
pulse attendance history
pulse attendance reconcile 27 --session 1
pulse attendance reconcile 28 --session 2
```

A collision is rejected. The user must decide which record identity is correct; PulseCLI does not assume that two rows are duplicates or merge them.

### Invalid/future dates and study values

New attendance and study entries and their correction paths reject future dates and malformed calendar values. The migration preserves existing malformed/future legacy rows. Attendance reports and study reports show the affected record IDs, and those records are excluded from trusted totals.

Review attendance history and correct a date if the intended date is known:

```bash
pulse attendance history
pulse attendance edit 27 --date 2026-11-24
```

Review study rows with `pulse study history`. Manual/eligible legacy rows can be corrected with `pulse study edit ID --date YYYY-MM-DD` or `--minutes N`; measured timer durations are not editable. Clock-timestamped rows cannot be moved away from the date represented by their start timestamp. If the record cannot be repaired safely, delete it explicitly after reviewing the ID:

```bash
pulse study delete 14
```

## Database and domain constraints

SQLite enforces the structural rules that can be expressed reliably in schema: primary/unique keys, foreign keys and actions, CHECK constraints, and required indexes. For v3 study durations, `typeof(duration_seconds)='integer'` is checked explicitly because SQLite's INTEGER affinity alone can still store values of other storage classes. Attendance session numbers use the same `typeof` check.

Domain functions enforce rules that depend on the current date or actual Python time semantics: no future completed dates, valid calendar dates, timezone-aware/naive timestamp consistency, measured timer elapsed-time consistency, exact whole-number Python inputs (including rejecting booleans), and manual-vs-timer timestamp meaning. These rules are tested at the domain layer and are not delegated solely to CLI option validation.

`PRAGMA integrity_check` and `PRAGMA foreign_key_check` are necessary but not sufficient for restore. Restore also verifies the schema version's required tables/columns/types, primary keys, uniqueness and partial-index predicates, foreign-key definitions/actions, CHECK SQL, migration ledger, settings values, and record-level invariants. Incompatible lookalike databases are rejected before replacement.

## Backup and restore

Create a consistent backup using SQLite's online backup API:

```bash
pulse backup ./pulse-backup.db
```

A destination that already exists is not overwritten unless `--force` is explicitly supplied. Backup writes to a temporary sibling, validates integrity and PulseCLI schema/data, then atomically moves the finished file into place.

Restore stages and validates a backup in the destination directory. An older supported backup is migrated only in the staged copy; the source backup is not changed. The staged v3 database is validated before it replaces the active file. The current database is preserved as a pre-restore safety copy when it exists; if the active database is corrupt, its raw bytes are preserved for recovery. A failure before replacement leaves the active database path unchanged.

PulseCLI processes coordinate through a per-database interprocess lock held for the complete operation. Managed connections, migrations, backups, read-only inspection, and restore all use the same lock. External SQLite tools and older app versions do not participate and must be closed before restore. PulseCLI does not remove WAL/SHM/journal sidecars.

## Recovery notes

- Keep the automatic `.pre-migration-*` backup. Do not delete or rename it until the new database has been reviewed.
- If the migration reports a failure, retain both the original DB and automatic backup; the entire pending migration transaction is rolled back.
- `pulse db status` is safe for inspecting an old database because it is read-only and does not migrate.
- `pulse restore BACKUP` restores a validated source and retains a pre-restore copy of the active destination.
- No downgrade migration is provided. If you need to return to v1.1.0, use a verified v1.1.0 backup with the appropriate older application after separately preserving the v1.1.1 database.


## PULSE-M01-R2 integrity corrections (application 1.1.2)

The SQLite schema remains **version 3**; no migration 4 is required. Released migrations 1, 2 and 3 are not rewritten. Version-aware validation now builds the expected schema signature from the trusted released migration functions and compares the complete user-defined table/index signature. This catches altered partial-index predicates, weakened table definitions, missing/extra indexes, unexpected views, and unexpected triggers. `integrity_check` and `foreign_key_check` remain necessary checks, not the schema trust decision.

### Trusted attendance semantics

A row contributes to trusted attendance only when its calendar date is valid and not in the future and its `session_number` is resolved. Historical rows with `session_number IS NULL` remain intact and appear in data-quality review with stable IDs. They do not contribute to trusted percentages or forecasts. Reports show the unresolved record IDs and class/lab grouping; a subject/type category with unresolved sessions is `DATA REVIEW`, and safety projections are withheld until reconciliation. Mixed resolved/unresolved date/type groups are separately identified. Reconciliation changes totals immediately and never merges or deletes records.

### Application operation coordination

PulseCLI coordinates all managed database connections and operations with a per-database interprocess lock held for the full connection lifetime. POSIX uses `flock`; Windows uses `msvcrt` byte-range locking. The operating system releases locks after process termination; the persistent `.pulsecli.lock` file is not itself a lock and can safely remain. Lock acquisition has a bounded timeout and reports a busy error. The lock spans migration backup plus migration, manual backup, read-only inspection, and restore staging/safety-copy/replacement.

This guarantee applies only to PulseCLI versions implementing the same lock protocol. External SQLite clients and older PulseCLI versions do not participate; close them before migration or restore. SQLite WAL/SHM/journal sidecars are never removed manually. Restore fails safely when a sidecar indicates unsupported active access.

### Migration backup consistency

The verified pre-migration snapshot is created while the same operation lock is held that excludes all cooperating PulseCLI writers. The lock remains held through the pending migrations' single `BEGIN IMMEDIATE` transaction and final validation. Thus no PulseCLI write can land between the snapshot and migration. External SQLite writers remain outside this coordination guarantee. Existing backups are uniquely named and are never overwritten.

### Study timestamp semantics

Manual study entries have no measured start/end timestamps. Timer entries require timestamps with a consistent timezone convention (both naive or both aware). Aware timestamps and the validation clock are compared as absolute UTC instants; naive timestamps use the host's local-naive clock convention. Future measured start or end instants are rejected. Historical future timer instants are preserved and identified in study data-quality output for review. The domain API accepts an injectable `now` value for deterministic tests.

### Domain transaction safety

Multi-statement semester-current selection, semester creation, and threshold updates use SQLite savepoints. If a domain operation fails and its exception is caught by a caller inside an outer transaction, the operation's partial changes are rolled back while unrelated caller work remains intact.

### Canonical schema limitations

The canonical schema contract is generated from the application's bundled migration functions; it is not inferred from untrusted backup SQL. Supported historical database layouts must match the released schema objects exactly after conservative formatting-whitespace normalization outside quoted tokens. SQL keyword case, string-literal contents and quoted-identifier contents are preserved; case-folding or removing identifier quotes would change SQL semantics and is not performed. User-added triggers, views, or indexes are intentionally rejected because they can change application behavior. Domain-level validation remains necessary for current-date rules and timezone semantics, which SQLite CHECK constraints cannot completely express.



## v1.1.3 (R3)

No schema migration was required. Schema version remains 3 and released migration
functions 1, 2 and 3 are unchanged. R3 tightens operational coordination and
validation only.

Backup and restore lock both canonical source and destination paths in sorted
order. This guarantee applies to cooperating current-version PulseCLI processes
on supported local filesystems. External SQLite clients and older releases do
not participate in the lock protocol. Close those clients before replacing a
database. Existing SQLite sidecars cause replacement to fail safely; do not
delete WAL, SHM or journal files manually.

SQL schema signatures collapse formatting whitespace only outside quoted SQL
tokens. Literal and quoted identifier contents are preserved. Custom schema
variants not matching a supported released schema are rejected.

Invalid or unresolved historical attendance remains preserved. Trusted totals
exclude invalid-date and unresolved-session rows; such records trigger DATA
REVIEW for affected categories. Legacy study rows with invalid measured data
remain quarantined; newly created timer/manual rows must satisfy the shared
study-record invariants to pass backup/restore validation.


## v1.1.4 — final M01 release gate

Schema version remains **3**. The release-gate patch does not modify migrations 1, 2 or 3 and does not add migration 4.

Completed attendance dates use one strict Python parser. Only canonical `YYYY-MM-DD` strings that represent real calendar dates and are not in the future are trusted. The recovery validator applies that parser to every resolved attendance row before backup creation or restore replacement. Invalid or future resolved rows therefore block backup/restore validation; they are not silently deleted or rewritten. Historical unresolved rows retain the existing quarantine treatment: they remain preserved, do not contribute to trusted totals, and can still be backed up/restored when their remaining database invariants are valid.

Dashboard aggregate all-clear wording is suppressed whenever unresolved, malformed or future attendance exists. The category classifier still distinguishes trusted resolved totals from invalid and unresolved counts, and the integer attendance calculation is unchanged.

PulseCLI also rejects database files with more than one filesystem hard link. Managed locks are keyed by canonical path rather than inode, so hard-link aliases cannot safely share the same lock identity. A multiply hard-linked database must be reduced to one link before it can be opened or used for backup/restore. Destructive destinations whose names end in `.pulsecli.lock`, `-wal`, `-shm` or `-journal` are reserved and refused. Relative paths and symbolic links continue to resolve to their canonical target.

The locking contract assumes a local filesystem that supports reliable OS advisory locking and hard-link counts. External SQLite tools, older PulseCLI versions and network filesystems are not coordinated or certified by this protocol.

The M02 timetable/forecast design is recorded in `docs/PULSE-M02-DESIGN.md`; schema v4 introduced the timetable model and schema v5 adds R1 forecast-integrity safeguards.

## v1.2.0.dev1 — M02-R1 implementation notes

Forecast targets from 1% to 99% are mathematical planning assumptions, not official institutional policy. Forecast commands are read-only. Future scheduled occurrences are eligible remaining sessions; same-day unlinked occurrences are pending; past unlinked occurrences require reconciliation; cancelled occurrences are excluded. Unknown semester snapshots are never assigned automatically. Unresolved or invalid source records, stale/incomplete schedule coverage and inconsistent links suppress definitive forecasts.


## Semester-date reconciliation and physical occurrence ambiguity

New attendance is accepted only within the inclusive start/end dates of the semester assigned at entry. When editing a historical row, PulseCLI checks the row's own `attendance.semester_id` snapshot, not the subject's current semester assignment. Legacy rows with unknown semester membership or undated semesters retain their previous review/support behavior; no semester is inferred. A pre-existing dated row outside its recorded semester is kept, excluded from trusted counts and identified in data quality/forecast review. After checking source records, explicitly correct its snapshot with `pulse attendance reconcile-semester RECORD_ID --semester NAME` where the target semester is dated and contains the attendance date.

Schema v5's `identity_conflict` marker preserves pre-existing v4 active duplicates. Do not clear this marker manually. Review the candidate occurrence IDs and cancel the erroneous candidate through `pulse timetable session cancel ID --reason TEXT`; the domain layer updates the quarantine state only when the remaining identity is unambiguous. An active physical identity is the tuple `(semester, subject, class/lab kind, date, start, end)`, independent of whether it originated from a weekly rule, additional class or reschedule.


## 1.2.0.dev2 — PULSE-M02-R2 quarantine lifecycle semantics

R2 does **not** change schema v5 and does not add migration 6. Released migrations 1–5 remain unchanged. These corrections change domain and forecast interpretation of the existing `scheduled_sessions.identity_conflict` marker and the trust gate for attendance links.

### Active versus cancelled duplicate candidates

- `status='scheduled' AND identity_conflict=1` represents an active ambiguous candidate. It is listed in `duplicate_schedule_identity`, prevents a definitive forecast in the affected scope, and is excluded from future remaining-session counts.
- `status='cancelled'` is historical. Its `identity_conflict` value is retained as provenance but is not, by itself, a forecast blocker. A cancelled row can still have a separate integrity problem—for example, an attendance row still linked to it. Such a link is reported as inconsistent and is not trusted.
- Explicit individual cancellation and rescheduling re-evaluate the active group. One surviving active candidate becomes unambiguous; two or more active candidates remain quarantined. Full-day holiday cancellation cancels every active occurrence on that semester date, so none remains an active duplicate blocker.
- Repeated generation recognizes an existing `(rule_id, recurrence_date)` identity, including an already-cancelled occurrence, and does not recreate it. This also avoids conflicting with the sole remaining candidate that was explicitly selected as the survivor.

### Attendance associated with a quarantined occurrence

New `attendance log ... --scheduled-session ID` operations and explicit `attendance link RECORD_ID SESSION_ID` operations require an active occurrence with `identity_conflict=0`. They fail before inserting or updating attendance when the target is actively quarantined. Ordinary manual attendance not linked to an ambiguous occurrence remains supported.

Historical attendance links already present in schema-v4/dev1 databases are preserved through v5 migration, backup and restore. They are never automatically reassigned or deleted. While the linked occurrence is actively quarantined, forecast assembly reports the linked attendance record ID under `ambiguous_linked_attendance`, reports active candidate occurrence IDs under `duplicate_schedule_identity`, and excludes the linked attendance from trusted attended/completed counts. Forecast scopes are filtered normally, so an unrelated subject or class/lab category is not suppressed.

### Explicit reconciliation workflow

1. Run the relevant subject or semester forecast and record the reported attendance and occurrence IDs.
2. Review the historical records against the authoritative register; PulseCLI never chooses a canonical row.
3. For the record(s) selected for correction, use explicit attendance edit/unlink, correction, or deletion as appropriate.
4. Explicitly cancel or reschedule the duplicate occurrence(s) that should not remain active. The remaining active candidate is unquarantined only when it is the sole active member of that exact physical-identity group.
5. Relink an eligible retained manual attendance record to the now-unambiguous occurrence if that is the reviewed outcome.
6. Run the forecast again. Only reconciled, structurally consistent attendance contributes to trusted totals.

Database recovery validation intentionally permits structurally valid historical attendance links to active quarantined candidates so they can be preserved and reviewed after restore. This does not make them trusted: the same forecast gate excludes them. New application writes cannot create such links. A backup/restore round trip preserves the markers, links and review state.


## v1.2.0.dev3 — final M02 attendance trust correction

Schema remains **v5**. There is no migration 6, and released migrations 1–5 remain unchanged. Dev3 uses the existing nullable `attendance.session_number` field to preserve unresolved identity when a user explicitly unlinks a record from an actively quarantined or structurally inconsistent scheduled occurrence.

The unlink operation is one SQLite `UPDATE` that clears `scheduled_session_id` and `session_number` together. It does not alter the attendance primary key, status, occurred date, semester snapshot, note or other historical fields. The row is excluded from trusted totals and reported as unresolved until the user explicitly assigns a verified session number through `pulse attendance reconcile RECORD_ID --session N`, or confirms deletion of a record independently identified as erroneous. Failed reconciliation does not change the row; the session-number uniqueness index rejects collisions. This is an application-level explicit decision, not an automatic reclassification of all unlinked records.

Unlinking from a structurally trustworthy, unambiguous active occurrence preserves the resolved `session_number`, so ordinary unlinking behavior remains compatible. An already-unlinked record from an older release is not guessed to have originated from a quarantined link; the previous relationship is not persisted and cannot safely be reconstructed.

`pulsecli.attendance_trust.assess_attendance_link_trust` is the common read-only decision used by attendance summaries, per-subject/global data-quality reports, dashboard classification and forecast assembly. A linked row is trusted only when the referenced occurrence exists, remains scheduled, has an unambiguous active physical identity, and matches the attendance subject, semester snapshot, kind, date and resolved identity. Active ambiguous links are reported separately from structurally inconsistent links. Both are excluded from trusted summaries and forecasts. Their stable attendance and occurrence IDs remain visible through review output.

The M03 analytics/portable-backup architecture is recorded in `docs/PULSE-M03-DESIGN.md`; its dev0 implementation and dev1 corrective release are documented in the 1.3.0.dev0/dev1 entries below. M03 introduces no persistent schema change.


## 1.3.0.dev0 — PULSE-M03 (schema-preserving analytics and portable backups)

M03 does **not** change database schema v5 and does not add migration 6. Released migration functions 1–5, all database tables/indexes/triggers, and historical data structures remain unchanged. No analytics aggregate, CSV/JSON metadata, portable manifest, export history or backup-package metadata is stored in the active academic database.

Analytics, exports and portable-backup metadata are generated from read-only query snapshots or private temporary files. Attendance analytics uses each row's stored `attendance.semester_id` snapshot and shared attendance-link trust checks. Study analytics uses an explicitly described calendar date window because `study_sessions` has no semester/subject foreign key. Analytics excludes unresolved or invalid attendance, unknown relevant semester snapshots, quarantined/inconsistent links, invalid study records and other relevant data-quality cases from trusted totals while retaining stable IDs and reason codes in review/export data.

CSV/JSON exports are not SQLite backups. They do not implement database import or restore. Portable `.pulsebackup` packages contain a verified SQLite snapshot created by the existing `backup_database` API. Inspection stages the package and calls the existing `restore_database` path to test compatibility. Apply revalidates and calls `restore_database` again; this preserves existing destination locks, pre-restore safety copies, canonical schema validation, sidecar protections and supported staged migration behavior. The portable ZIP wrapper is not a parallel SQLite recovery engine.

See `docs/EXPORT-FORMATS.md` for the versioned CSV/JSON field contracts and `docs/PORTABLE-BACKUP-FORMAT.md` for the exact portable ZIP manifest, limits and restore semantics.


## 1.3.0.dev1 — PULSE-M03-R1 (no schema change)

M03-R1 keeps SQLite schema version **5** and does not add migration 6. Released migration functions 1–5 and the certified attendance/forecast calculation functions remain unchanged. Export publication and portable-backup publication use the existing source/destination operation locks and database destination protections; they do not alter schema or write export metadata into the academic database.

Portable backup manifest `schema_version` is a non-negative integer matching the actual database `PRAGMA user_version`. Schema zero is accepted only for the genuine original legacy-v1 table layout that passes the existing canonical recovery validator. Empty or arbitrary schema-zero databases remain invalid. Packaging does not migrate or rewrite the source database; inspection/preview stage through the existing recovery path and report the resulting supported schema, while restore apply independently revalidates and uses `restore_database`. Static manifest `table_counts`, when supplied, must match the staged database in inspect, preview and restore. Optional date-relative `data_quality_counts` are informational.

CSV/JSON/portable output publication refuses recognizable SQLite database content even with explicit overwrite, coordinates cooperating PulseCLI source and destination operations in deterministic lock order, and revalidates destination state before atomic publication. This assumes supported local filesystems and cooperating PulseCLI processes; non-cooperating external applications and network filesystems are not certified.

Analytics date ranges are inclusive and capped at 3,660 days whether explicitly entered or inherited from semester boundaries. Period buckets include only valid canonical dates inside the selected range. Excluded rows outside the requested range remain visible in global data-quality output but are not assigned to trend buckets. `partial_period` denotes a calendar bucket clipped by the selected range. `observation_status` and `incomplete_observation` distinguish a completed period from the unfinished current week/month or a future period.


## 1.3.0.dev2 — PULSE-M03 final historical compatibility correction (no schema change)

This release retains schema version **5** and migration functions 1–5 unchanged. Portable snapshot metadata collection checks the actual source schema before requesting attendance trust classifications. Schema-v0 through v4 snapshots retain exact static table counts; attendance trust metrics that require schema-v5 fields are omitted, not represented as zero. The compatibility preview is migrated using the existing `restore_database` engine, then reports full current-schema data-quality information separately. No alternate migration or attendance-trust implementation is introduced.
