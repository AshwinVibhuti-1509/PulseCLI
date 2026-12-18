# PulseCLI Analytics Export Formats

**Status:** Implemented in PulseCLI `1.3.0.dev1`  
**Database schema:** 5  
**Format identifiers:** `pulsecli.analytics-csv` and `pulsecli.analytics-export`

This document is the version-1 interchange contract implemented by `pulse export csv` and `pulse export json`. These are analytics/data-portability exports, **not database backups** and not inputs to a database restore operation.

## 1. Common behavior

Both formats are created from one coordinated, read-only SQLite snapshot. Export does not initialize or migrate a database and does not change academic records, settings, migration history, or timetable generation metadata. The export requires an existing supported schema-v5 database.

Attendance uses the historical `attendance.semester_id` snapshot. The current subject semester is never substituted for that stored value. Attendance is trusted only when its identity, canonical date, completion status, historical semester membership, semester boundaries, and optional scheduled-session link all pass the same M03 trust evaluation. The link-specific decision reuses `assess_attendance_link_trust`.

Study sessions have no stored `semester_id` or `subject_id`. Their inclusion in a semester report is therefore based only on the selected semester's calendar date window (or the explicit `--from`/`--through` window for an undated semester). This is not evidence of verified semester or subject membership. Subject and class/lab filters do not filter study records.

Raw source rows can be included even when excluded from trusted analytics. Each attendance and study record has `trust_state` and `quality_reason_codes`. Excluded rows never contribute to trusted aggregate totals. Past scheduled occurrences without recorded attendance are schedule-quality information, never synthetic skipped-attendance rows. Cancelled occurrences are not future eligible sessions.

Default free-text policy: attendance notes, scheduled-session notes, and cancellation reasons are omitted/blank unless `--include-notes` is supplied. Subject names, subject codes, study topics, room labels and other textual values remain present and can still contain personal information. Exports are unencrypted; store and share them accordingly.

## 2. CSV bundle

### 2.1 Container and manifest

The CSV export is one UTF-8 ZIP bundle with exactly these members, in the following creation order:

1. `manifest.json`
2. `attendance.csv`
3. `study_sessions.csv`
4. `subjects.csv`
5. `semesters.csv`
6. `scheduled_sessions.csv`
7. `analytics.csv`

The manifest has these fields:

| Field | Type | Meaning |
|---|---|---|
| `format` | string | Exactly `pulsecli.analytics-csv` |
| `format_version` | integer | Exactly `1` |
| `application_version` | string | PulseCLI version that created the export |
| `schema_version` | integer | Source schema version, currently `5` |
| `generated_at` | string | Snapshot generation time, UTC ISO-8601 ending in `Z` |
| `scope` | object | Selected semester, optional subject/kind, inclusive date range, thresholds and study-attribution semantics |
| `notes_included` | boolean | Whether free-text attendance/schedule notes and cancellation reasons were included |
| `encoding` | string | Exactly `UTF-8` |
| `newline` | string | Exactly `LF` (`\n`) |
| `spreadsheet_text_safety` | string | Describes the formula-like-text prefixing policy |
| `files` | object | Each CSV filename maps to its exact ordered `columns` and data `rows` count |

The `files` object describes the six CSV members, not `manifest.json` itself.

### 2.2 CSV serialization rules

Files use UTF-8, LF line endings, Python's standard `csv` module and conventional CSV quoting. Column order is fixed as documented below. Data records are sorted deterministically by stable ID or by the documented aggregate order.

CSV has no native null type. A stored SQL `NULL`, a blank optional value, or a text field omitted by the notes policy is represented by an empty field. Integer IDs and counts are written as decimal numbers; boolean values are lowercase `true`/`false`; arrays of quality reason codes are joined with semicolons. Consumers must use the manifest and column contract rather than guessing types from presentation.

Textual fields that, after leading whitespace, begin with `=`, `+`, `-`, or `@` are prefixed with an apostrophe to reduce spreadsheet formula interpretation. Numeric fields are not transformed. This transformation is specific to CSV. JSON preserves original text. The apostrophe policy is not a cryptographic or general-purpose sanitization mechanism.

### 2.3 Exact column order and field meaning

`attendance.csv`:

| Order | Column | Meaning |
|---:|---|---|
| 1 | `id` | Stable attendance record ID, integer |
| 2 | `subject_id` | Stable subject ID, integer |
| 3 | `semester_id` | Stored historical semester snapshot; empty if unknown |
| 4 | `kind` | `class` or `lab` as stored |
| 5 | `status` | `attended` or `skipped` as stored |
| 6 | `occurred_on` | Stored local calendar date text |
| 7 | `session_number` | Resolved session identity; empty if unresolved |
| 8 | `scheduled_session_id` | Explicit occurrence link; empty if unlinked |
| 9 | `entry_provenance` | `scheduled_linked` if the explicit link is non-null; otherwise `unknown`. A NULL link is **not** inferred to mean manually entered |
| 10 | `trust_state` | `trusted` or `excluded` under the selected analytics trust policy |
| 11 | `quality_reason_codes` | Semicolon-separated machine-readable reasons; empty if trusted |
| 12 | `note` | Empty by default; original text only with `--include-notes` |
| 13 | `created_at` | Stored timestamp text |

`study_sessions.csv`:

`id`, `topic`, `duration_seconds`, `started_at`, `ended_at`, `session_date`, `entry_method`, `trust_state`, `quality_reason_codes`, `created_at`.

`entry_method` preserves stored `timer`, `manual`, or legacy values. Timer-measured duration and manual estimates are reported separately. An unavailable/unrecognized provenance is reported as legacy/unknown; it is not inferred from topic text.

`subjects.csv`:

`id`, `name`, `code`, `semester_id`, `created_at`.

`semesters.csv`:

`id`, `name`, `starts_on`, `ends_on`, `is_current`, `created_at`.

`scheduled_sessions.csv`:

`id`, `rule_id`, `recurrence_date`, `semester_id`, `subject_id`, `kind`, `scheduled_on`, `starts_at`, `ends_at`, `room`, `note`, `origin`, `status`, `replaces_session_id`, `cancellation_reason`, `identity_conflict`, `trust_state`, `quality_reason_codes`, `created_at`, `updated_at`.

For this file, `trust_state` is `excluded` for an active scheduled occurrence with an unresolved physical-identity conflict, `trusted` for an active unambiguous scheduled occurrence, and `informational` for non-active/history rows such as cancellations. A cancelled occurrence may retain `identity_conflict=1` as historical provenance; that marker alone is not an active forecast blocker. `note` and `cancellation_reason` are blank unless `--include-notes` is supplied.

`analytics.csv`:

`record_type`, `period_grain`, `period_key`, `period_start`, `period_end`, `partial_period`, `current_period`, `subject_id`, `kind`, `topic`, `entry_method`, `attended`, `skipped`, `completed`, `attendance_percentage`, `primary_target_percent`, `primary_target_met`, `secondary_target_percent`, `secondary_target_met`, `study_seconds`, `study_sessions`, `review_state`, `excluded_attendance_records`, `excluded_study_records`, `observation_status`, `incomplete_observation`.

`record_type` values are:

- `overall`: semester/scope attendance summary.
- `category`: class or lab attendance summary.
- `subject`: subject-specific overall, class and lab summaries.
- `study_summary`: total trusted study activity for the date window, or `UNAVAILABLE` when no date window can be assigned.
- `study_method`: timer, manual-estimate, or legacy/unknown study totals.
- `study_topic`: trusted study totals grouped by normalized stored topic key; `topic` contains the displayed topic.
- `period`: combined daily, ISO-weekly, or calendar-month attendance/study trend bucket.

`period_grain` is `summary`, `semester_date_window`, `daily`, `weekly`, or `monthly` as applicable. Weekly keys use ISO `YYYY-Www` and periods run Monday through Sunday. Monthly keys use `YYYY-MM`. Partial buckets retain full calendar `period_start`/`period_end` boundaries and set `partial_period=true` when the selected date window covers only part of them; it means **range-clipped**, not unfinished. `current_period` identifies the bucket containing the injected/current reference date when that date is included in the selected window. The two final columns are an additive version-1 extension introduced in PulseCLI 1.3.0.dev1: `observation_status` is one of `complete`, `in_progress`, or `future`; `incomplete_observation=true` marks a current weekly or monthly period whose calendar end is still after the reference date. This distinguishes an unfinished current period from a range-clipped partial period without changing the meaning of either pre-existing field. Consumers of format version 1 should ignore unknown/additional columns; existing column names and their order are unchanged, and the two new columns are appended.

Only records with a canonical date inside the selected inclusive range contribute to daily/weekly/monthly buckets, including excluded-record bucket counts. Excluded records outside that range remain visible in the global data-quality record lists and in raw record exports, but are not counted in trend buckets. Malformed or noncanonical date records remain unplaceable review records and are not assigned to a period.

Attendance target met/below decisions use integer cross-products (`attended * 100 >= target_percent * completed`); percentages are display values only. Target result fields are empty for no-data or non-attendance rows. Study totals are not subject- or kind-filtered because the database has no such study relationships.

### 2.4 CLI examples

```text
pulse export csv semester3.zip --semester "Semester 3"
pulse export csv subject3.zip --semester "Semester 3" --subject "Engineering Mathematics" --kind class
pulse export json semester3.json --semester "Semester 3" --include-notes
pulse export csv semester3.zip --semester "Semester 3" --overwrite
```

Existing destinations are refused by default. `--overwrite` is explicit. Publication uses a temporary sibling and atomic publication under the existing coordinated source/destination path locks. Immediately before publication, destination aliases, hard-link count, reserved names and content are revalidated while the locks are held. A recognizable SQLite database is never replaced by CSV, JSON or portable backup output, even with `--overwrite`; detection uses the SQLite file header as well as conservative common database-suffix checks, not extensions alone. Ordinary supported CSV/JSON/ZIP files can be overwritten explicitly. Cooperating PulseCLI processes on supported local filesystems share the lock protocol; non-cooperating external programs and network filesystems are outside this coordination guarantee. Failures do not publish a partial export or replace the existing target.

## 3. Versioned JSON export

### 3.1 Envelope

The top-level required fields are:

| Field | Type | Meaning |
|---|---|---|
| `format` | string | Exactly `pulsecli.analytics-export` |
| `format_version` | integer | Exactly `1`; booleans are not accepted as integers |
| `application_version` | non-empty string | Creating PulseCLI version |
| `schema_version` | non-negative integer | Actual source schema version; schema `0` is accepted only for a genuine original legacy-v1 layout that passes the canonical recovery validator; current schema is `5` |
| `generated_at` | string | Snapshot timestamp, UTC ISO-8601 `Z` value |
| `scope` | object | Selected scope and attribution metadata |
| `analytics` | object | Full trusted aggregates, trends and review summaries |
| `data_quality` | object | Excluded records, reasons, schedule issues and generation coverage |
| `records` | object | Source record collections |

`privacy` is an additional informational object describing note inclusion and confirming that this is not a database restore format.

### 3.2 Record collections

`records` contains the following arrays:

- `subjects`: source subject rows and stable IDs.
- `semesters`: the selected semester row, including its original date boundaries.
- `attendance`: relevant source attendance rows with all stored IDs, historical `semester_id`, nullable `scheduled_session_id`, trust state and reason-code array. `entry_provenance` is `scheduled_linked` or `unknown`; NULL links are not inferred as manual.
- `study_sessions`: date-window study rows and preserved excluded rows, including the stored `entry_method`, duration, timestamp values, trust state and reason-code array.
- `scheduled_sessions`: relevant scheduled rows, including cancelled historical rows, stable IDs, replacement links and physical-identity provenance.
- `study_unplaceable`: additional review descriptors for study rows whose malformed date cannot be assigned to a calendar bucket; corresponding raw rows remain in `study_sessions`.

Each array element is a JSON object. Nullable database values are JSON `null`, numeric IDs and counts remain JSON numbers, and arrays remain JSON arrays. Date and timestamp strings retain their stored meanings; date-only values are not converted into UTC instants. Original text is retained in JSON, including text which is apostrophe-prefixed only in CSV.

### 3.3 Notes and privacy

By default, `note` fields are omitted from attendance and scheduled-session JSON objects; scheduled `cancellation_reason` is also omitted. `--include-notes` includes these original stored strings. Study topics and subject names remain present by design and may contain personal information. The output is unencrypted.

### 3.4 Validation and non-import policy

`validate_json_export` checks the format identifier, supported version, required envelope sections, schema version type, record-section arrays and record-object shapes. Unsupported format versions are rejected. It is a format-validation helper, **not** a JSON importer, schema migration path, or database restore authorizer. M03 does not implement JSON import.

## 4. Supported limits and known semantics

- Explicit date ranges are inclusive and limited to 3,660 days.
- Dated semesters default to their inclusive stored start/end calendar range, subject to the same bound.
- Undated semesters require an explicit `--from` and `--through` range for study analytics; otherwise study analytics are `UNAVAILABLE`.
- Study activity beside a semester is a date-window attribution only, not verified semester membership. Study rows have no subject or class/lab relationship.
- Analytics describe currently stored and currently trusted rows; they are not historical as-of reconstructions.
- Read-only operations use the existing database coordination lock. An advisory lock file may be created under the supported operating model; the academic database contents remain unchanged.
