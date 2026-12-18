# PulseCLI

**A local academic planner for the terminal** · Python 3.10+ · SQLite · MIT

PulseCLI connects a semester timetable to the attendance you actually record. See what is scheduled today, check how a missed session would affect a target, and review study time by week. Everything runs on your computer.

**1.4.0rc1** is a release candidate for evaluation. The commands below use local distribution files.

## Install

Start in a folder containing the wheel. Create a virtual environment with `python -m venv .venv`. Activate it with `.\.venv\Scripts\Activate.ps1` in PowerShell or `. .venv/bin/activate` in a POSIX shell.

```console
python -m pip install ./PulseCLI-1.4.0rc1-py3-none-any.whl
python -m pip check
pulse --help
```

Alternatively, install `./pulsecli-1.4.0rc1.tar.gz` with pip. Installation normally fetches dependencies. The wheel contains PulseCLI alone. To prepare a matching offline installation, run the first command below on a connected machine with the same Python version and platform. Transfer the entire wheelhouse to the offline machine, then run the last two commands there.

```console
python -m pip download --only-binary=:all: --dest wheelhouse ./PulseCLI-1.4.0rc1-py3-none-any.whl
python -m pip install --no-index --find-links wheelhouse pulsecli==1.4.0rc1
python -m pip check
```

The application needs no account, network connection or hosted database. The CLI imports Click, Typer and Rich. Uninstall the application with `python -m pip uninstall pulsecli`. Your academic files remain in place.

## Try a fictional semester

Use an empty folder. Set a separate practice database in the current shell. On Windows use `$env:PULSECLI_DB = "$PWD\practice.db"`. In a POSIX shell use `export PULSECLI_DB="$PWD/practice.db"`. An explicit `--db PATH` takes priority. With neither setting, the default is `~/.pulsecli/pulse.db`.

```console
pulse init
pulse semester add "Autumn" --start-date 2026-08-03 --end-date 2026-12-31 --current
pulse subject add "Linear Algebra" --semester Autumn --code MA201
pulse timetable rule add "Linear Algebra" --weekday 1 --start 09:00 --end 10:00 --semester Autumn --room A12
pulse timetable generate --semester Autumn
pulse today --date 2026-08-03
```

The first Monday should show a pending class. **PENDING never counts as skipped.** Read the occurrence ID before logging. For a new practice database with occurrence 1, record the class once its date has passed.

```console
pulse attendance log "Linear Algebra" attended --date 2026-08-03 --scheduled-session 1
pulse today --date 2026-08-03
pulse attendance history
pulse attendance report
```

An attendance record has its own ID. If you discover an error, use that record ID with `pulse attendance edit 1 --status skipped`. Never assume that an attendance ID equals an occurrence ID.

## Daily decisions

| Question | Command |
|---|---|
| What is on my schedule? | `pulse today` |
| Can I model two more classes attended and one skipped? | `pulse forecast scenario "Linear Algebra" --attend 2 --skip 1 --semester Autumn` |
| How do my targets compare with the remaining timetable? | `pulse forecast` |
| How do I record 35 minutes of practice? | `pulse study log "Matrix methods" 35` |
| Where did this week's study time go? | `pulse study report --days 7` |
| How are attendance and study changing? | `pulse analytics weekly --semester Autumn` |

Use your real semester dates when planning. A scenario is temporary. For example, attending 8 of 10 completed classes gives 80%. Another attended class and one skipped class yield 9 of 12, or 75%. Attendance targets are mathematical planning assumptions. Check institutional policy separately. Review incomplete timetable coverage and unresolved records before relying on forecasts.

A read-only diagnostic can finish with exit 0 without producing a validated report. If you see **UNVALIDATED**, preserve the database and investigate the listed records. The diagnostic provides no trusted totals. Use `pulse --no-color today` or `pulse --ascii today` for simpler output.

## Keep a recoverable copy

Use new filenames for each snapshot. Restore to an unused path and inspect the result before considering any replacement of your working database.

```console
pulse backup ./autumn.db
pulse portable-backup create ./autumn.pulsebackup
pulse portable-backup inspect ./autumn.pulsebackup
pulse portable-backup restore-preview ./autumn.pulsebackup
pulse --db ./review.db portable-backup restore ./autumn.pulsebackup --confirm
pulse --db ./review.db attendance history
pulse --db ./raw-review.db restore ./autumn.db --yes
```

**Backups are unencrypted.** The portable package includes the SQLite records and a manifest. SHA-256 detects changes against a trusted digest. It cannot prove who created a file. Protect backups and accept restore files only from sources you trust.

Use `pulse export csv ./summary.zip --semester Autumn` or `pulse export json ./summary.json --semester Autumn` to analyze records elsewhere. Notes are excluded by default. Names, dates, topics and other identifying data can still appear. Inspect files before sharing, share only what is needed, and keep databases, exports and terminal captures out of public repositories.

## How it works

The Typer CLI collects input and Rich renders results. Attendance, timetable and study services validate locally stored records. Forecasts use integer arithmetic. Analytics and exports read snapshots through the shared SQLite layer. Recovery validates files before publishing a restored database. Schema 5 retains migrations 1–5.

Use a local disk with reliable locking and hard links. Avoid network drives, synchronized working folders and concurrent edits from external SQLite tools. Windows 11 with PowerShell 7 and Linux are the local verification targets. Native macOS and hosted CI remain unverified. The configuration targets CPython 3.10–3.14.

## Source and tests

The source includes a CLI guide, export and backup format references, migration notes and a testing guide under `docs/` and at the repository root. In a dedicated test environment, prepare a wheelhouse using `verification.txt` and set `PULSECLI_WHEELHOUSE` to its absolute path. Run the following from the checkout.

```console
python -W default::ResourceWarning -m unittest discover -s tests -v
python -m compileall -q pulsecli tests
```

See `docs/TESTING.md` for build and installation checks. PulseCLI is distributed under the MIT license. See LICENSE.
