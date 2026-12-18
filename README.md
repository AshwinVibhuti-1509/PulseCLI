# PulseCLI

Plan a semester, record attendance and see how many classes you still need to attend. PulseCLI keeps a timetable separate from what actually happened. **An unrecorded class never becomes a skip.**

Use **Core** in a terminal or **Studio** in a browser. Both run locally without an account, cloud database or paid API.

[Run Core](#run-core) Â· [Run Studio](#run-studio) Â· [Forecast math](#how-many-classes-do-i-need) Â· [Verification](#verification) Â· [Screenshots](screenshots/)

![Studio command centre with trusted attendance, class and lab rates, a timetable and a record awaiting review](screenshots/command-centre.png)

*Actual Studio RC2 capture using fictional demonstration data. The demo follows the local calendar, so dates and totals change.*

## Choose an edition

| | [Core 1.4.0rc1](core/) | [Studio 1.0.0-rc.2](studio/) |
|---|---|---|
| Interface | Python CLI with Typer and Rich | React and TypeScript workstation |
| Best for | Repeatable commands, record reconciliation and portable database recovery | Visual planning, quick logging, charts and interactive scenarios |
| Storage | Local SQLite file, schema 5 | IndexedDB v1, separate Demo and Local workspaces |
| Recovery | SQLite snapshots and validated `.pulsebackup` archives | Mode-specific Studio JSON backups |
| Starting data | Empty database | Fictional demo with an optional personal workspace |

Each edition owns its records. They share forecast rules and a reference test set. There is no automatic sync or cross-edition restore.

## Run Core

From the repository root, create a virtual environment with Python 3.10 or later.

```sh
python -m venv .venv
```

Activate it with `.\.venv\Scripts\Activate.ps1` in Windows PowerShell or `. .venv/bin/activate` on macOS or Linux. Then install the local package.

```sh
python -m pip install ./core
pulse --help
```

Try a fictional semester in a **new** practice database. All commands below specify the file explicitly.

```sh
pulse --db practice.db init
pulse --db practice.db semester add "Autumn" --start-date 2026-08-03 --end-date 2026-12-31 --current
pulse --db practice.db subject add "Linear Algebra" --semester Autumn --code MA201
pulse --db practice.db timetable rule add "Linear Algebra" --weekday 1 --start 09:00 --end 10:00 --semester Autumn --room A12
pulse --db practice.db timetable generate --semester Autumn
pulse --db practice.db today --date 2026-08-03
```

Inspect the occurrence ID before recording an outcome. For a live forecast use your own semester dates. The [CLI guide](core/docs/CLI-GUIDE.md) covers logging, corrections, study sessions and exports.

## Run Studio

From the repository root, use Node.js 24 and npm.

```sh
cd studio
npm ci
npm run build
npm run preview
```

Open the local address printed by Vite. On Windows, after building, you can also run **Launch Studio.cmd** inside `studio/`. For a standalone site, serve the contents of `studio/dist/` over HTTPS or loopback. The [hosting guide](docs/hosting.md) explains the first load, offline cache and upgrades.

Start in **Demo mode**. Select a pending session, record an outcome, then open **Forecast lab** and try **Minimum to target**. Study tracker separates measured time from manual estimates. Analytics groups study by date window, without assuming it belongs to a particular semester.

| Weekly timetable | Study and attendance analytics |
|---|---|
| [![Week view with classes, labs and explicit session states](screenshots/timetable.png)](screenshots/timetable.png) | [![Weekly attendance and study duration for the selected date range](screenshots/analytics.png)](screenshots/analytics.png) |

[See the mobile layout](screenshots/mobile.png) Â· [Studio usage and recovery](studio/README.md)

## How many classes do I need?

In this example, 214 of 239 completed sessions were attended. With 204 more scheduled, an 85% target requires **377 of 443** by semester end. That means attending at least **163** of the remaining 204. There is room for **41** future absences if the timetable holds. Five unresolved or pending sessions make this forecast provisional.

![Forecast lab showing a target of 85 percent, 163 required future attendances and 41 permissible absences](screenshots/forecast-lab.png)

Let **A** be trusted attended sessions, **T** trusted completed sessions, **N** eligible future sessions and **P** a whole percentage from 1 to 99. The minimum future attendance count is

```text
required = max(0, ceil((P Ã— (T + N) âˆ’ 100 Ã— A) / 100))
```

- If `T + N = 0`, there is no forecast. If `required > N`, the target is unreachable. Otherwise the absence budget equals `N âˆ’ required`.
- A scenario with `x` future attends and `y` future skips tests `100 Ã— (A + x) â‰¥ P Ã— (T + x + y)` for a nonzero denominator. Unmodeled sessions stay out of the calculation.
- Decisions use integers before display rounding. Cancelled sessions do not add opportunities. Pending and unresolved outcomes stay out of trusted totals. Targets are planning assumptions, not institutional rules.

## Architecture

```mermaid
flowchart TB
  subgraph Core
    CLI[Typer CLI] --> Python[Python validation and forecasting]
    Python <--> SQLite[(SQLite v5)]
    SQLite --> Portable[Portable backup]
  end
  subgraph Studio
    UI[React views and simulator] --> TS[TypeScript validation and forecasting]
    TS <--> IDB[(IndexedDB v1)]
    IDB --> JSON[Studio backup]
  end
  Python -. math checks .-> Cases[1199 reference cases]
  TS -. math checks .-> Cases
```

[Core migrations](core/MIGRATIONS.md) Â· [Studio architecture](docs/architecture.md) Â· [Verification guide](docs/verification.md)

## Data integrity, privacy and recovery

**Core** uses local transactions and explicit occurrence links. Use a local disk with reliable locking. Keep a [portable backup](core/docs/PORTABLE-BACKUP-FORMAT.md) and restore to an unused path before replacing working data.

**Studio** validates records and checks the workspace revision on writes. Backups are bound to Demo or Local. A stale file read cannot redirect a restore to the other workspace. A suspect timer can be reviewed or discarded without losing academic records.

Browser storage is specific to the origin and profile. Clearing site data or browser eviction can remove it. Downloads and backups are unencrypted. Keep them private and out of Git. Studio caches its interface and local assets after a successful first load. A static host can receive asset requests. Academic records stay in the browser.

## Verification

The project owner reports **independent engineering PASS** decisions for both versions. These are separate developer checks on the combined source tree, with Core tested at the CI width of 80 columns. No hosted CI result is claimed.

| Check | Local evidence |
|---|---|
| Core regression suite | 357 passed on Ubuntu WSL. On Windows, 356 passed, 1 symlink test skipped because the account lacked Windows symlink privileges |
| Studio unit tests | 1,236 passed, including 1,199 reference cases |
| Browser acceptance | 37 Playwright tests passed in Chromium |
| Forecast parity | The checkout's Python functions matched all 1,199 cases, including 254 expected rejections |
| Static build | All 13 files matched the accepted RC2 site byte for byte |

The accepted Studio Engineering page predates the final independent decision. Its pending label records the status when that build was frozen. See [verification details](docs/verification.md) for test boundaries.

## Limitations

A forecast depends on the sessions you enter. Missing schedule rules can change the result. The Studio terminal supports a read-only command subset. Browser storage is not a permanent backup. Automated browser and accessibility checks do not cover every device or assistive technology. See [Studio limitations](docs/studio-limitations.md).

## License

PulseCLI is distributed under the [MIT License](LICENSE). Studio's build includes third-party notices and the licenses for its bundled fonts.

