import { useState } from "react";
import { summary, pct, fmt } from "./domain";
import { forecast, scenario, safety } from "./math";
import { Page, Filters, useStudio, Link } from "./ui";
import { Plot } from "./Charts";
function Control({
  label,
  value,
  change,
  min = 0,
  max,
}: {
  label: string;
  value: number;
  change: (n: number) => void;
  min?: number;
  max: number;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <div>
      <label className="between">
        {label}
        <input
          type="number"
          min={min}
          max={max}
          value={draft ?? value}
          onBlur={() => setDraft(null)}
          onChange={(e) => {
            if (e.target.value && e.target.validity.valid) {
              change(+e.target.value);
              setDraft(null);
            } else setDraft(e.target.value);
          }}
        />
      </label>
      <input
        aria-label={label + " slider"}
        type="range"
        min={min}
        max={max}
        value={value}
        onChange={(e) => {
          setDraft(null);
          change(+e.target.value);
        }}
      />
      {draft !== null && (
        <small className="risk">
          Use a whole number from {min} to {max}. Showing last valid result.
        </small>
      )}
    </div>
  );
}
export function Forecast() {
  const { t, today } = useStudio();
  const [sub, setSub] = useState(""),
    [kind, setKind] = useState(""),
    [p, setP] = useState(85);
  const {
    a,
    t: total,
    n,
    review,
    rate,
  } = summary(
    t.meetings.filter(
      (m) => (!sub || m.sub === sub) && (!kind || m.kind === kind),
    ),
    today,
  );
  const [future, setFuture] = useState<number | null>(null),
    [miss, setMiss] = useState(0);
  const fs = Math.min(miss, n),
    fa = Math.min(n - fs, future ?? n - fs);
  const f = forecast(a, total, n, p),
    s = scenario(a, total, n, p, fa, fs),
    safe = safety(a, total, p);
  const steps = Math.min(n, 200);
  const indices = new Set([
    ...Array.from({ length: steps + 1 }, (_, i) =>
      steps ? Math.round((i * n) / steps) : 0,
    ),
    fa,
    fa + fs,
  ]);
  const points = [...indices]
    .sort((a, b) => a - b)
    .map((k) => {
      const r = scenario(
        a,
        total,
        n,
        p,
        Math.min(k, fa),
        Math.min(Math.max(k - fa, 0), fs),
      );
      return {
        label: "+" + k,
        value:
          k <= fa + fs ? pct(r.projected_attended, r.projected_total) : null,
        best: pct(a + k, total + k),
      };
    });
  return (
    <>
      <Page title="Forecast lab">
        <Filters {...{ sub, setSub, kind, setKind }} />
      </Page>
      {review.length > 0 && (
        <div className="warn between">
          Provisional · {review.length} pending or unresolved sessions excluded.
          <Link to="attendance/review">Review records</Link>
        </div>
      )}
      <div className="metrics">
        {[
          ["Trusted today", fmt(rate), a + " of " + total + " attended"],
          ["Remaining", n, "Active sessions after today"],
          [
            "Required attends",
            f.required_future_attended ?? "—",
            f.no_data
              ? "No sessions"
              : f.reachable
                ? "Target reachable"
                : "Target unreachable",
          ],
          [
            "Absences allowed",
            f.maximum_absence_buffer ?? "—",
            f.reachable ? "At semester end" : "No defined buffer",
          ],
        ].map(([k, v, c]) => (
          <section className="metric" key={k}>
            {k}
            <b>{v}</b>
            <small>{c}</small>
          </section>
        ))}
      </div>
      <div className="split">
        <section>
          <h2>Scenario controls</h2>
          <Control
            label="Planning target (%)"
            value={p}
            change={setP}
            min={1}
            max={99}
          />
          <Control
            label="Future attended"
            value={fa}
            change={(v) => {
              setFuture(v);
              setMiss(Math.min(fs, n - v));
            }}
            max={n}
          />
          <Control
            label="Future skipped"
            value={fs}
            change={(v) => {
              setMiss(v);
              setFuture(Math.min(fa, n - v));
            }}
            max={n}
          />
          <p>
            Increasing a count reduces the other when needed.{" "}
            {s.unmodeled_remaining} unmodeled sessions excluded.
          </p>
          <div className="row">
            <button
              onClick={() => {
                setFuture(null);
                setMiss(0);
              }}
            >
              Attend all
            </button>
            <button
              disabled={!f.reachable}
              onClick={() => {
                setFuture(f.required_future_attended);
                setMiss(f.maximum_absence_buffer ?? 0);
              }}
            >
              Minimum to target
            </button>
          </div>
        </section>
        <section className="projection">
          <h2>
            {s.partial ? "Partial scenario" : "Full scenario"} ·{" "}
            {fmt(pct(s.projected_attended, s.projected_total))}
          </h2>
          <p>
            {s.no_data
              ? "No outcomes modeled."
              : s.projected_attended +
                " / " +
                s.projected_total +
                " · " +
                (s.meets_target ? "Meets" : "Below") +
                " " +
                p +
                "%"}{" "}
            · Best possible{" "}
            {fmt(pct(f.maximum_possible_attended, f.maximum_possible_total))}
          </p>
          <div className="legend">
            <span>Scenario</span>
            <span>Target</span>
            <span>All attended</span>
          </div>
          <Plot points={points} target={p} name="Scenario" compare />
          <small>
            Additional sessions, attends first then skips. The scenario stops at
            the modeled count.
          </small>
        </section>
      </div>
      <p>
        {f.no_data
          ? "No trusted history or future sessions. Log attendance or build a schedule."
          : safe.no_data
            ? "No trusted outcomes yet."
            : safe.consecutive_attends_needed !== null
              ? safe.consecutive_attends_needed +
                " consecutive attends needed to reach target without further skips."
              : safe.skips_available +
                " immediate skips available at the current target."}{" "}
        Uses only entered sessions. Targets are planning assumptions, not
        institutional policy.
      </p>
    </>
  );
}
