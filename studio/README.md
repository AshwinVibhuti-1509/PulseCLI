# PulseCLI Studio

Studio 1.0.0-rc.2 is the browser edition of [PulseCLI](../README.md). It runs as a static site. It does not connect to the Core database.

## From source

Run these commands in this directory with Node.js 24.

```sh
npm ci
npm run dev
```

Use `npm run build` for a production site in `dist/`. Then use `npm run preview` or double-click **Launch Studio.cmd** on Windows. The launcher expects a built dist directory next to it. It serves the site at `http://127.0.0.1:41819/` and stops when you close the server window. Use a consistent URL and browser profile to reopen the same records. Opening index.html directly does not provide the required origin.

## Daily workflow

1. Inspect **Demo mode** using fictional data. Select the mode button for the storage disclosure and switch to Local before entering your records.
2. Edit the initial semester or add a semester from the top bar. Add subjects in **Attendance**.
3. Create weekly rules or single sessions in **Timetable**. Record explicit outcomes on the scheduled rows. Deleting a linked outcome preserves the schedule.
4. Use **Attendance → Review** to resolve missing outcomes. Try an attendance target in **Forecast lab**.
5. Add topics in **Study tracker**. A running timer includes time away. The recorded date is the finish date. Manual estimates remain distinct.
6. In **Data & recovery**, save a backup outside the browser. JSON and CSV exports are separate from the versioned backup file.

## Recovery

Select the workspace that matches your backup. A restore replaces that workspace after validation and confirmation. Leaving the page or switching modes cancels a pending read. If a second tab saves first, reload and select the file again.

A running timer with an invalid clock or more than 365 elapsed days prevents Pause and Finish. Correct the clock or confirm Discard. You can omit that timer from a recovery backup after confirmation. The original remains in the browser until you discard it. External backups with invalid timers fail strict validation.

See [architecture](../docs/architecture.md), [hosting](../docs/hosting.md), [limitations](../docs/studio-limitations.md) and [local test results](TEST_RESULTS.md).

