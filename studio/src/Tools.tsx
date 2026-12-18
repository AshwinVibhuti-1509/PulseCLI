import { useState, useRef, useLayoutEffect } from "react";
import {
  Database,
  HardDrive,
  FileJson,
  Download,
  ArrowRight,
  Monitor,
  Layers3,
  CodeXml,
} from "lucide-react";
import { Page, useStudio } from "./ui";
import { backup, csv, download, restore } from "./store";
import {
  demo,
  timerProblem,
  day,
  sorted,
  state,
  summary,
  fmt,
  period,
  duration,
  sum,
  add,
  type Data,
  type Term,
} from "./domain";
import { forecast, scenario } from "./math";
export function DataTools() {
  const { mode, d, edit, save, rev, busy, dialogOpen } = useStudio();
  const readId = useRef(0);
  // Supersede pending reads on unmount, navigation, edits or another dialog.
  useLayoutEffect(
    () => () => {
      readId.current++;
    },
    [mode, rev, busy, dialogOpen],
  );
  const [problem, setProblem] = useState("");
  const prefix = "PulseCLI-" + mode + "-" + day();
  return (
    <>
      <Page title="Data & recovery" />
      <div className="two">
        <section>
          <h2>
            <HardDrive />
            {mode} workspace
          </h2>
          <p>
            {mode === "Demo"
              ? "Fictional practice data. Open a local workspace for your own records."
              : "Your own data is isolated from the demo."}{" "}
            IndexedDB is specific to this origin and browser profile. Anyone
            using the profile can read these records. Browser cleanup and
            eviction can erase them. No external transmission, telemetry or
            account.
          </p>
          <p>
            {d.terms.length} semesters ·{" "}
            {d.terms.flatMap((t) => t.meetings).length} sessions ·{" "}
            {d.logs.length} study entries ·{" "}
            {(new Blob([JSON.stringify(d)]).size / 1024).toFixed(1)} KiB of JSON
          </p>
          <button onClick={() => edit({ type: "Switch" })}>
            Switch workspace
          </button>
        </section>
        <section>
          <h2>
            <Download />
            Export records
          </h2>
          <p>
            JSON keeps all workspace data including Unicode and IDs. CSV
            contains sessions and study entries for spreadsheets, with
            formula-sensitive text escaped. Keep downloads private.
          </p>
          <div className="row">
            <button
              onClick={() =>
                download(prefix + ".json", JSON.stringify(d, null, 2))
              }
            >
              Export JSON
            </button>
            <button onClick={() => download(prefix + ".csv", csv(d))}>
              Export CSV
            </button>
          </div>
        </section>
        <section>
          <h2>
            <FileJson />
            Studio backup · v1
          </h2>
          <p>
            Save an unencrypted backup of this workspace before clearing site
            data. Restore only from matching Studio backups. SQLite .pulsebackup
            files and plain exports are incompatible.
          </p>
          <button
            className="primary"
            onClick={() => {
              const issue = timerProblem(d.timer);
              if (
                issue &&
                !confirm(
                  issue +
                    " Create a backup without this unfinished timer? All saved records will be included. The timer in this browser will stay unchanged.",
                )
              )
                return;
              download(
                prefix + ".studio.json",
                backup(issue ? { ...d, timer: null } : d, mode),
              );
            }}
          >
            Create backup
          </button>
          <label>
            Restore backup
            <input
              type="file"
              accept=".json"
              disabled={busy}
              onChange={async (e) => {
                const id = ++readId.current;
                const file = e.target.files?.[0];
                e.target.value = "";
                if (!file) return;
                setProblem("");
                try {
                  const text = await file.text();
                  if (id !== readId.current) return;
                  const data = restore(text, mode);
                  edit({ type: "Restore", data, mode, rev });
                } catch (err) {
                  if (id !== readId.current) return;
                  setProblem(
                    "Backup rejected. " +
                      (err instanceof SyntaxError
                        ? "Invalid JSON."
                        : String(err)),
                  );
                }
              }}
            />
          </label>
          {problem && (
            <p className="risk" role="alert">
              {problem}
            </p>
          )}
        </section>
        <section>
          <h2>Reset demonstration</h2>
          <p>
            Rebuild fictional data around today’s date. Only the Demo workspace
            is replaced. Local data stays intact.
          </p>
          <button
            className="danger"
            disabled={mode !== "Demo"}
            onClick={() => {
              if (
                confirm(
                  "Replace all demo records and timer with fresh fictional data?",
                )
              )
                void save((data) => Object.assign(data, demo()));
            }}
          >
            Reset demo data
          </button>
        </section>
      </div>
    </>
  );
}
export function Engineering() {
  return (
    <>
      <Page title="Engineering" />
      <section>
        <h2>PulseCLI · Python 1.4.0rc1</h2>
        <p>
          An offline academic planner linking explicit attendance to semester
          schedules, study history and integer projections. The Python release
          has 21 production modules, 357 independently passing regression tests
          and 50 registered findings closed within tested scopes, per the
          release brief.
        </p>
        <div
          className="diagram"
          role="group"
          aria-label="PulseCLI architecture"
        >
          <strong>
            <CodeXml />
            Python CLI
          </strong>
          <ArrowRight />
          <strong>Trust checks + math</strong>
          <ArrowRight />
          <strong>
            <Database />
            SQLite v5
          </strong>
          <ArrowRight />
          <strong>Portable backup</strong>
        </div>
        <div className="diagram" role="group" aria-label="Studio architecture">
          <strong>
            <Monitor />
            React Studio
          </strong>
          <ArrowRight />
          <strong>TypeScript + validation</strong>
          <ArrowRight />
          <strong>
            <Layers3 />
            IndexedDB v1
          </strong>
          <ArrowRight />
          <strong>JSON backup</strong>
        </div>
        <p>
          Studio is a separate browser implementation. A Python generator runs
          the original safety, forecast and scenario functions against 1,199
          cases for TypeScript comparison. Studio verification is documented in
          TEST_RESULTS.md. Independent Studio certification is pending.
        </p>
      </section>
      <div className="two">
        <section>
          <h2>Python milestones</h2>
          <ol>
            {[
              "Academic record integrity and reconciliation",
              "Timetable generation and forecasting",
              "Analytics and portable recovery",
              "Command-line experience and reporting",
              "Release candidate and final verification",
            ].map((x) => (
              <li key={x}>{x}</li>
            ))}
          </ol>
        </section>
        <section>
          <h2>SQLite migrations</h2>
          <ol>
            {[
              "Initial schema",
              "Academic record integrity",
              "Record identity and validation",
              "Timetable and attendance forecasting",
              "Forecast integrity and scope coverage",
            ].map((x) => (
              <li key={x}>{x}</li>
            ))}
          </ol>
        </section>
      </div>
      <section className="scroll">
        <table>
          <thead>
            <tr>
              <th>Capability</th>
              <th>PulseCLI</th>
              <th>Studio 1.0 RC2</th>
            </tr>
          </thead>
          <tbody>
            {[
              [
                "Interaction",
                "Python terminal",
                "Web UI and command simulator",
              ],
              [
                "Validation",
                "Legacy reconciliation and quarantine",
                "Strict writes and import rejection",
              ],
              ["Recovery", "SQLite portable backup", "Versioned browser JSON"],
              [
                "Forecast",
                "Read-only semester report",
                "Interactive partial scenarios",
              ],
              [
                "Offline runtime",
                "Installed Python package",
                "Local static build or cached site",
              ],
            ].map((row) => (
              <tr key={row[0]}>
                {row.map((x) => (
                  <td key={x}>{x}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}
const commands = [
  "pulse --help",
  "pulse today",
  "pulse stats",
  "pulse attendance report",
  "pulse forecast",
  "pulse forecast scenario",
  "pulse analytics weekly",
  "pulse study report",
];
export function simulate(cmd: string, t: Term, d: Data, today: string) {
  const s = summary(t.meetings, today);
  const report = (rows: Term["meetings"]) => {
    const x = summary(rows, today);
    return (
      x.a +
      "/" +
      x.t +
      " trusted · " +
      fmt(x.rate) +
      " · " +
      x.review.length +
      " to review"
    );
  };
  const example =
    'pulse forecast scenario "' +
    (t.subjects[0]?.name || "Subject") +
    '" --attend 2 --skip 1';
  if (cmd === "pulse --help") return [...commands, example, "clear"].join("\n");
  if (cmd === "pulse today")
    return (
      sorted(t.meetings.filter((m) => m.date === today && m.scheduled))
        .map((m) =>
          [
            m.start,
            t.subjects.find((x) => x.id === m.sub)?.name,
            m.kind,
            m.room,
            state(m, today),
          ].join(" · "),
        )
        .join("\n") || "No scheduled sessions."
    );
  if (cmd === "pulse attendance report")
    return (
      t.subjects
        .map(
          (x) =>
            x.name + " · " + report(t.meetings.filter((m) => m.sub === x.id)),
        )
        .join("\n") || "No subjects."
    );
  if (
    cmd === "pulse stats" ||
    cmd === "pulse study report" ||
    cmd === "pulse study report --days 7"
  ) {
    const logs = d.logs.filter(
      (l) => l.date >= add(today, -6) && l.date <= today,
    );
    return (
      "Last 7 days · " +
      duration(sum(logs)) +
      " study across all topics" +
      (cmd === "pulse stats"
        ? "\n" +
          report(
            t.meetings.filter(
              (m) => m.date >= add(today, -6) && m.date <= today,
            ),
          )
        : "\n" +
          d.topics
            .map(
              (x) =>
                x.name +
                " · " +
                duration(sum(logs.filter((l) => l.topic === x.id))),
            )
            .join("\n"))
    );
  }
  if (cmd === "pulse analytics weekly") {
    const weeks = Array.from(
      new Set(
        t.meetings
          .filter((m) => m.date <= today)
          .map((m) => period(m.date, "Weekly")),
      ),
    ).sort();
    return (
      weeks
        .map(
          (w) =>
            w +
            (w === period(today, "Weekly") ? " (partial)" : "") +
            " · " +
            report(
              t.meetings.filter(
                (m) => period(m.date, "Weekly") === w && m.date <= today,
              ),
            ),
        )
        .join("\n") || "No stored sessions."
    );
  }
  if (cmd === "pulse forecast") {
    const f = forecast(s.a, s.t, s.n, 85);
    return (
      report(t.meetings) +
      "\n85% planning target · " +
      s.n +
      " remaining · " +
      (f.no_data
        ? "No data"
        : f.reachable
          ? f.required_future_attended + " required"
          : "Unreachable") +
      (s.review.length ? " · provisional" : "")
    );
  }
  if (cmd.startsWith("pulse forecast scenario")) {
    const match =
      /^pulse forecast scenario "(.+)" --attend (\d+) --skip (\d+)$/.exec(cmd);
    if (!match) return "Usage: " + example;
    const subject = t.subjects.find((x) => x.name === match[1]);
    if (!subject) return "Unknown subject. Check pulse attendance report.";
    const x = summary(
      t.meetings.filter((m) => m.sub === subject.id),
      today,
    );
    const r = scenario(x.a, x.t, x.n, 85, +match[2], +match[3]);
    return (
      r.projected_attended +
      "/" +
      r.projected_total +
      " · 85% target · " +
      (r.no_data ? "No data" : r.meets_target ? "Met" : "Below") +
      " · " +
      r.unmodeled_remaining +
      " excluded" +
      (x.review.length ? " · provisional" : "")
    );
  }
  return "Unsupported command. Try pulse --help.";
}
export function Terminal() {
  const { t, d, today } = useStudio();
  const [lines, setLines] = useState<string[]>([]),
    [history, setHistory] = useState<string[]>([]),
    [index, setIndex] = useState(0),
    [value, setValue] = useState("");
  const field = useRef<HTMLInputElement>(null),
    out = useRef<HTMLPreElement>(null);
  function run(input: string) {
    const cmd = input.trim();
    if (!cmd) return;
    setHistory([...history, cmd]);
    setIndex(history.length + 1);
    setValue("");
    let response = "";
    try {
      response = simulate(cmd, t, d, today);
    } catch (err) {
      response = String(err);
    }
    setLines(cmd === "clear" ? [] : [...lines, "$ " + cmd + "\n" + response]);
    requestAnimationFrame(() => {
      field.current?.focus();
      out.current?.scrollTo(0, out.current.scrollHeight);
    });
  }
  return (
    <>
      <Page title="Terminal" />
      <section>
        <h2>PulseCLI browser simulator</h2>
        <p>
          Read-only subset · selected semester · no Python or shell execution.
          Use ↑ ↓ for history.
        </p>
        <div className="row">
          {commands.map((c) => (
            <button key={c} onClick={() => run(c)}>
              {c}
            </button>
          ))}
        </div>
        <pre role="log" ref={out}>
          {lines.join("\n\n") ||
            "$ pulse --help" + "\n" + simulate("pulse --help", t, d, today)}
        </pre>
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            run(value);
          }}
        >
          <code>$</code>
          <input
            aria-label="Command"
            ref={field}
            value={value}
            style={{ flex: 1 }}
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => {
              if (["ArrowUp", "ArrowDown"].includes(e.key)) {
                e.preventDefault();
                const i = Math.max(
                  0,
                  Math.min(
                    history.length,
                    index + (e.key === "ArrowUp" ? -1 : 1),
                  ),
                );
                setIndex(i);
                setValue(history[i] || "");
              }
            }}
          />
          <button>Run</button>
        </form>
      </section>
    </>
  );
}
