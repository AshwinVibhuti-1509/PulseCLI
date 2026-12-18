import { useState } from "react";
import {
  summary,
  period,
  range,
  sum,
  duration,
  fmt,
  trusted,
  type Meeting,
  type Log,
} from "./domain";
import { Page, SubjectStats, useStudio, Empty, Link } from "./ui";
import { Plot } from "./Charts";
export function buckets<T extends { date: string }>(rows: T[], unit: string) {
  const map = new Map<string, T[]>();
  for (const row of rows) {
    const k = period(row.date, unit);
    if (!map.has(k)) map.set(k, []);
    map.get(k)!.push(row);
  }
  return [...map].sort(([a], [b]) => a.localeCompare(b));
}
export function Analytics() {
  const { t, d, today } = useStudio();
  const [from, setFrom] = useState(t.from),
    [to, setTo] = useState(t.to),
    [unit, setUnit] = useState("Weekly");
  const within = (row: { date: string }) =>
    row.date >= from && row.date <= to && row.date <= today;
  const rows = t.meetings.filter(within),
    records = rows.filter((m) => trusted(m, today)),
    logs = d.logs.filter(within);
  const series = buckets<Meeting>(records, unit).map(([label, list]) => ({
    label,
    value: summary(list).rate,
  }));
  const study = buckets<Log>(logs, unit).map(([label, list]) => ({
    label,
    value: sum(list) / 3600,
  }));
  const valid = from && to && from <= to && from >= t.from && to <= t.to;
  const [hover, setHover] = useState("");
  const stats = [
    ...d.topics
      .map((x) => ({
        name: x.name,
        time: sum(logs.filter((l) => l.topic === x.id)),
      }))
      .filter((x) => x.time),
    ...["Timer", "Manual"].map((name) => ({
      name: name + " total",
      time: sum(logs.filter((l) => l.source === name)),
    })),
  ];
  const end = to < today ? to : today;
  const daily = new Map(buckets(records, "Daily"));
  return (
    <>
      <Page title="Analytics">
        <Link to="forecast">Compare forecast scenarios</Link>
      </Page>
      <div className="row">
        <label>
          From
          <input
            type="date"
            value={from}
            min={t.from}
            max={t.to}
            onChange={(e) => {
              setFrom(e.target.value);
              setHover("");
            }}
          />
        </label>
        <label>
          Through
          <input
            type="date"
            value={to}
            min={t.from}
            max={t.to}
            onChange={(e) => {
              setTo(e.target.value);
              setHover("");
            }}
          />
        </label>
        <div className="tabs">
          {["Daily", "Weekly", "Monthly"].map((v) => (
            <button
              key={v}
              aria-pressed={v === unit}
              onClick={() => setUnit(v)}
            >
              {v}
            </button>
          ))}
        </div>
      </div>
      {!valid ? (
        <p role="alert">
          Choose an ordered range inside {t.from} – {t.to}.
        </p>
      ) : (
        <>
          <p>
            Stored outcomes through {end}. {rows.length - records.length}{" "}
            pending, unresolved or cancelled excluded. Missing periods omitted.{" "}
            {end === today &&
              from <= today &&
              period(today, unit) + " is in progress."}{" "}
            ISO weeks start Monday. Edge periods use selected dates only.
          </p>
          <div className="two">
            <section>
              <h2>
                {unit} attendance · {fmt(summary(records).rate)}
              </h2>
              <div className="legend">
                {["Class", "Lab"].map((k) => {
                  const s = summary(records.filter((m) => m.kind === k));
                  return (
                    <b key={k}>
                      {k} {s.a}/{s.t} · {fmt(s.rate)}
                    </b>
                  );
                })}
                <span>85% target</span>
              </div>
              <Plot points={series} target={85} bars />
            </section>
            <section>
              <h2>
                {unit} study · {duration(sum(logs))}
              </h2>
              <p>All topics within these dates, regardless of semester.</p>
              <Plot points={study} bars name="Study" unit="h" />
            </section>
            <section>
              <h2>Subjects vs planning target</h2>
              <SubjectStats rows={records} />
            </section>
            <section>
              <h2>Study distribution</h2>
              {logs.length ? (
                stats.map((x, i) => (
                  <div className="distribution" key={i}>
                    <span>{x.name}</span>
                    <meter
                      aria-label={x.name}
                      min={0}
                      max={sum(logs)}
                      value={x.time}
                    />
                    <code>{duration(x.time)}</code>
                  </div>
                ))
              ) : (
                <Empty>No study entries.</Empty>
              )}
            </section>
          </div>
          <section>
            <h2>Recorded attendance heatmap</h2>
            <p>
              Daily rate · gray unknown · rose below 75% · amber 75–&lt;85% ·
              mint 85–100%
            </p>
            {records.length ? (
              <>
                <div className="heat">
                  {range(from, end).map((s) => {
                    const { rate, a, t } = summary(daily.get(s) || []),
                      message =
                        s +
                        " · " +
                        (t ? a + "/" + t + " · " + fmt(rate) : "No records");
                    return (
                      <button
                        key={s}
                        aria-label={message}
                        title={message}
                        onFocus={() => setHover(message)}
                        onMouseEnter={() => setHover(message)}
                        onClick={() => setHover(message)}
                        style={{
                          background:
                            rate === null
                              ? "#344258"
                              : rate < 75
                                ? "#fb7185"
                                : rate < 85
                                  ? "#fbbf24"
                                  : "#34d399",
                        }}
                      />
                    );
                  })}
                </div>
                <p aria-live="polite">
                  {hover || "Select a day to inspect its count."}
                </p>
              </>
            ) : (
              <Empty>No trusted outcomes.</Empty>
            )}
          </section>
        </>
      )}
    </>
  );
}
