# PulseCLI CLI Guide (1.4.0rc1)

This guide describes the release candidate command-line interface. PulseCLI is an offline-first local application. Its runtime uses Python, Click, Typer, Rich and SQLite; it has no hosted service, account, telemetry, cloud sync or runtime network requirement.

## 1. Choose a database explicitly

The default database is `~/.pulsecli/pulse.db`. For a new installation, an explicit path makes the target unambiguous:

```console
pulse --db ./college-records.db init
```

The root `--db PATH` option must appear before the command. The alternative is to set `PULSECLI_DB` in the shell before invoking PulseCLI:

```console
# POSIX shell
export PULSECLI_DB="./college-records.db"
pulse init

# PowerShell
$env:PULSECLI_DB = ".\college-records.db"
pulse init
```

`--db` overrides `PULSECLI_DB`. Both are local filesystem paths. Keep the database in a directory you control and back it up before moving or replacing it.

## 2. First-run setup

PulseCLI does not create sample semesters, subjects, attendance or study data. Create only the records that reflect your actual academic context:

```console
pulse --db ./college-records.db init
pulse --db ./college-records.db semester add "Semester 1" --start-date 2026-08-01 --end-date 2026-12-31 --current
pulse --db ./college-records.db subject add "Engineering Mathematics" --code 24MAT301 --semester "Semester 1"
pulse --db ./college-records.db subject add "Programming in C" --code 24CS302 --semester "Semester 1"
pulse --db ./college-records.db config attendance --primary 85 --secondary 75
pulse --db ./college-records.db semester list
pulse --db ./college-records.db subject list
```

The attendance thresholds are whole-number planning thresholds (defaults: 85% primary and 75% secondary). They are not statements of official college policy.

### Optional timetable setup

If the timetable is known and you want planned occurrences, add recurring rules and explicitly generate them:

```console
pulse --db ./college-records.db timetable rule add "Engineering Mathematics" --weekday 1 --start 09:00 --end 10:00 --semester "Semester 1" --room "Room 201"
pulse --db ./college-records.db timetable generate --semester "Semester 1"
pulse --db ./college-records.db timetable week --semester "Semester 1"
pulse --db ./college-records.db timetable calendar --month 2026-08 --semester "Semester 1"
```

Weekday values use ISO numbering: Monday is `1`, Sunday is `7`. Timetable generation creates planned occurrences only. It does not create completed attendance or infer that an absence occurred.

## 3. Daily use

### Review the day

```console
pulse --db ./college-records.db today
pulse --db ./college-records.db today --semester "Semester 1" --date 2026-08-03
```

`pulse today` is read-only. It shows the selected date and semester, scheduled occurrence IDs, time, subject, class/lab kind, optional room, and the explicit recorded outcome where one exists. It distinguishes:

- `PENDING`: no attendance row is explicitly linked to the occurrence. This is **not** treated as skipped.
- `ATTENDED` or `SKIPPED`: a trusted, explicitly linked attendance outcome, with the stable attendance record ID.
- `CANCELLED`: a cancelled timetable occurrence; no absence is invented.
- `REVIEW` / `AMBIGUOUS`: a link, identity, or attendance record needs reconciliation; the outcome is excluded from trusted totals.
- Unlinked attendance rows: displayed separately. A row without a resolved session identity is marked unresolved, not guessed into a timetable occurrence.

If normal validation rejects an attendance link, `today` returns a read-only **UNVALIDATED - DIAGNOSTIC ONLY** notice with the original error and suspect attendance and occurrence IDs across the database. Further domain errors may exist. This view makes no schedule or attendance claims. Exit 0 means the diagnostic was displayed. No records are repaired.

On a validated database, the summary counts only completed trusted attendance records. Future-dated, unresolved, inconsistent, ambiguous, or out-of-window rows do not inflate the trusted count. A historical `--date` shows currently stored outcomes; it is not an as-of reconstruction of what was known on that historical date.

Read-only commands do not initialize a missing database or migrate an older database. Use the explicit `init` or `db migrate` command when you decide to create or migrate a local database.

### Record an actual attendance decision

When an occurrence is shown, use its occurrence ID to link the explicit outcome:

```console
pulse --db ./college-records.db attendance log "Engineering Mathematics" attended --scheduled-session 17 --note "Present"
pulse --db ./college-records.db attendance history
pulse --db ./college-records.db attendance report
```

For a class without a generated timetable occurrence, use the ordinary attendance command and choose the actual session identity:

```console
pulse --db ./college-records.db attendance log "Programming in C" attended
pulse --db ./college-records.db attendance log "Programming in C" skipped --session 2 --note "Second class"
```

Correct an existing row by its stable ID. For a legacy row with unresolved identity, inspect the original register before assigning a session number:

```console
pulse --db ./college-records.db attendance edit 27 --status attended --note "Corrected after checking register"
pulse --db ./college-records.db attendance reconcile 28 --session 2
```

Reconciliation is an explicit data correction. PulseCLI does not guess a session number, merge records, or rewrite a stable attendance ID.

## 4. Study tracking

Use a real timer when measuring a focus block:

```console
pulse --db ./college-records.db study timer "Data Structures" --minutes 25 --break-minutes 5
pulse --db ./college-records.db study history
pulse --db ./college-records.db study report
```

For study time entered as an estimate, use a manual log; it stores a duration without inventing clock timestamps:

```console
pulse --db ./college-records.db study log "Algorithms" 45 --date 2026-08-03
```

Timer-measured sessions and manual estimates retain their separate provenance in reports and exports.

## 5. Read-only reporting and exports

```console
pulse --db ./college-records.db attendance report
pulse --db ./college-records.db stats --days 7
pulse --db ./college-records.db forecast
pulse --db ./college-records.db forecast scenario "Engineering Mathematics" --attend 4 --skip 1 --semester "Semester 1"
pulse --db ./college-records.db analytics semester "Semester 1"
pulse --db ./college-records.db analytics weekly --semester "Semester 1"
pulse --db ./college-records.db analytics monthly --semester "Semester 1"
pulse --db ./college-records.db export csv ./semester-export.zip --semester "Semester 1"
pulse --db ./college-records.db export json ./semester-export.json --semester "Semester 1"
```

Forecast scenarios are temporary mathematical assumptions. `DATA REVIEW` is a report state, not a command failure. Attendance forecasts are not official institutional policy. Analytics, forecasts, `today`, and exports preserve the source database contents. Export commands write a separate output file; CSV note/text cells are formula-safe, while JSON retains original text. Notes are omitted by default unless `--include-notes` is explicitly requested.

## 6. Backups and restore

The historical raw SQLite backup command remains:

```console
pulse --db ./college-records.db backup ./college-records-backup.db
pulse --db ./raw-recovery.db restore ./college-records-backup.db --yes
```

Portable backups remain a separate command group:

```console
pulse --db ./college-records.db portable-backup create ./college-records.pulsebackup
pulse --db ./college-records.db portable-backup inspect ./college-records.pulsebackup
pulse --db ./college-records.db portable-backup restore-preview ./college-records.pulsebackup
pulse --db ./restored.db portable-backup restore ./college-records.pulsebackup --confirm
```

Inspect a backup before restoring it. Restore operations validate the source and use the existing coordinated SQLite recovery path. Do not treat the CSV/JSON analytics exports as database restore packages.

## 7. Help, color and terminal width

```console
pulse --help
pulse today --help
pulse attendance log --help
pulse --no-color today
pulse --ascii today
```

Root help groups commands by workflow: Academic setup, Daily activity, Study tracking, Attendance planning and timetable, Analytics and export, and Recovery and maintenance. Each child command retains its existing path and options.

`--no-color` disables Rich color styling in normal output, root/child/nested help, and usage errors. A non-empty `NO_COLOR` environment variable applies the same rule. `--ascii` selects ASCII box borders and application-generated separators in help, errors, and normal output. These switches work when supplied before the command. When neither opt-out is active, normal Rich styling remains available even in a forced-color terminal. User-entered text is not transliterated; Unicode subject names, notes and room labels remain intact.

At narrow widths the `today`, attendance report, stats, forecast and forecast scenario, analytics, dashboard, study and key history/timetable views use compact labeled layouts where a table would truncate essential values. Subject names and notes wrap rather than being destructively shortened; stable IDs, class/lab/overall distinctions, counts, targets, dates, status and review reasons remain visible. The attendance-history table is retained only at widths of 140 columns or more; the timetable session list uses cards at widths below 160 because its full metadata cannot fit legibly in narrower tables. Regular table layouts remain at wider widths.

## 8. Exit-code expectations

| Exit code | Meaning |
|---:|---|
| `0` | Command completed. A successful report can contain `DATA REVIEW` or `NO DATA`. |
| `1` | Domain/input validation failed, such as an impossible calendar date or an invalid attendance status. |
| `2` | Typer/Click usage error or an operational database/recovery failure, such as a missing database for a read-only view, unsupported database structure, or invalid backup package. |

The command-specific exception behavior remains authoritative; unexpected programming errors are not deliberately converted into routine input errors. PulseCLI does not assign a new exit code to `DATA REVIEW`.

## 9. Local data and offline operation

The SQLite database is local and contains personal academic records. Store backups and exports accordingly. The application does not send this data to a service. The application runtime makes no network calls. Installation resolves Click, Typer, Rich and their dependencies. Prepare a local wheelhouse before installing offline. Backups are unencrypted. SHA-256 can detect changes but does not authenticate the sender. Keep shared exports private and inspect the contents before sending.
