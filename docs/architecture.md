# Studio architecture and invariants

```mermaid
flowchart LR
  Views[React workspaces] --> Summary[Trusted summary]
  Terminal[Read-only simulator] --> Summary
  Summary --> Math[Integer safety and forecasts]
  Views --> Draft[Cloned workspace draft]
  Backup[JSON backup] --> Validate
  Draft --> Validate[Shape and relationship checks]
  Validate --> Tx[Revision-checked write]
  Tx --> Store[(IndexedDB v1)]
  Store --> Views
  Reference[Python reference] --> Generator[Offline fixture generator]
  Generator --> Tests[Vitest parity]
  Math --> Tests
```

The [Core CLI](../core/README.md) has its own database layer, migrations and validation. There is no runtime bridge between Python and React. The [fixture replay](../scripts/check_parity.py) checks the TypeScript reference inputs against the bundled Python functions at development time.

## State boundaries

The shell reads the hash route and the active semester. Workspaces share a typed React context. A change begins with a structured clone. Strict Zod parsing inside the transaction checks primitives, enumerations and versions. Cross-record validation then checks uniqueness, membership, generation, dates and cancellations. Only a completed IndexedDB transaction publishes the new snapshot to React. The v1 database pulsecli-studio contains one workspace store with a root record containing rev, mode, Demo and Local. A read/write transaction compares the saved revision and atomically replaces the root. A stale tab must reload. This deliberately favors coherent backups over high write throughput.

Demo initializes once per origin. Its day-relative fixture uses stable sequential IDs and a fixed pseudo-random sequence, with a repeatable reset given the same host date. User records use crypto.randomUUID. Only demo is seeded with sample activity. Switching or restoring never merges modes. No app code sends records to an external endpoint. The static host can still receive ordinary requests for assets.

## Session identity

A semester owns its own subjects, rules, holiday dates and meetings. Subject edits preserve their ID. The physical key combines the containing semester, subject ID, class/lab kind, local date, start and end. A changed room cannot bypass the active uniqueness check. Time spans must be ordered on a single day. Manual attendance is an unscheduled meeting with an explicit outcome. Linked attendance is an optional outcome on a scheduled meeting. Removing it cannot destroy the occurrence.

A recurring rule expands every seven days from the first date through its inclusive end. Every generated occurrence keeps its rule ID and origin date after rescheduling. Validation checks that each expected origin appears exactly once. A holiday preserves the occurrence with a distinct cancellation reason. Removing the holiday restores only that reason. A date with outcomes cannot become a holiday.

## Trust and forecasting

Calendar arithmetic operates on ISO dates with UTC day offsets to avoid daylight saving drift. The clock supplies the local calendar date. A trusted count includes only validated, active attended or skipped outcomes through today. Unrecorded sessions in the past require review. Todayâ€™s unrecorded sessions are pending. All other active scheduled sessions after today supply the remaining count. Explicit unresolved outcomes are excluded.

For A attended, T completed, N remaining and target P in 1â€“99, the minimum future attends equal max(0, ceil((P Ã— (T + N) âˆ’ 100 Ã— A) / 100)). More than N is unreachable. The buffer is N minus the minimum only when reachable. T + N = 0 yields no answer. Current safety uses floor((100A âˆ’ PT) / P) when on target, otherwise ceil((PT âˆ’ 100A) / (100 âˆ’ P)) consecutive attends. A scenario with X attends and Y skips tests 100(A + X) â‰¥ P(T + X + Y). It excludes the N âˆ’ X âˆ’ Y unmodeled sessions and rejects negative or excess counts. Zero modeled denominator has no verdict. The numerical domain bounds each count at 10Â¹Â² to keep products exactly representable. Display rounding never decides a threshold.

Forecast is a present-day plan. Analytics instead groups current stored records by included calendar dates and recomputes each rate from aggregate counts. ISO weeks use the Thursday year and the week of January 4. The rolling dashboard series samples the last 20 trusted outcomes at the end of each recorded day. Miniature graphs show recent cumulative attendance and study on recorded days. Time gaps do not create observations.

## Study and recovery

Study topics and logs belong to the workspace. Analytics clips study dates to the chosen semester window without asserting a subject or semester relationship. The running timer stores accumulated milliseconds and a nullable epoch start. Rendering updates a clock, while pause and finish use timestamps. Finishing truncates to seconds and writes a log and clears the timer together.

### PS-001 Â· Restore identity

A file selection captures the mode and current revision before the first await. Every subsequent selection invalidates prior selections. The layout effect invalidates pending work during unmount and on changes to mode, revision, busy status or dialog visibility. Both successful and rejected stale reads are ignored. The restore dialog names the captured workspace. Its request is distinct from ordinary edit functions.

On confirmation the shell checks mode and revision. The read/write transaction checks them against the root it actually read, strictly validates the candidate again, then replaces only the captured key on that root. The other slot is taken from the transaction read. There is no fallback to whichever mode happens to be current. Failed or stale saves do not publish state.

### PS-002 Â· Timer lifecycle

Type, range and topic validation still apply to every timer. For ordinary persisted state, the validator compares topic, elapsed milliseconds and start instant to the same slot already on disk. For that unchanged timer only, elapsed wall time is a runtime condition. Neither loading nor displaying a warning triggers a write. A timer in one mode cannot block the other solely because it aged or its clock moved backwards.

The Study view polls the clock for a running timer. Pause and Finish are disabled on a time anomaly and check again in their handlers. Correcting a future-start condition can recover the original session. Confirmed Discard removes only the timer. Valid paused timers do not accrue time. Both fresh timer changes and incoming restore data must pass strict time checks. A backup made during a warning can omit the unfinished timer only after separate confirmation. The full plain JSON export still includes the original timer.

Plain JSON exports the current Data object. A restore envelope has format pulsecli-studio, version 1, mode and data. Only a complete valid matching envelope reaches confirmation. CSV flattens meetings and finished study logs, doubles embedded quotes, quotes every field and prefixes formula-sensitive text with an apostrophe. Browser backups are plaintext and provide no signature or SQLite interoperability.

