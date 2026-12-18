import { useState } from "react";
import {
  Activity,
  BookOpen,
  FlaskConical,
  Timer,
  TriangleAlert,
  CalendarDays,
  ChartNoAxesCombined,
  Layers3,
  CalendarClock,
} from "lucide-react";
import {
  summary,
  sorted,
  trusted,
  fmt,
  add,
  short,
  monday,
  range,
  sum,
  duration,
  pct,
  type Meeting,
} from "./domain";
import {
  Page,
  Quick,
  Link,
  SubjectStats,
  Sessions,
  useStudio,
  colors,
} from "./ui";
import { Plot, Spark } from "./Charts";
function rolling(rows: Meeting[], window: number) {
  let count = 0;
  return rows.map((r, i) => {
    count += Number(r.outcome === "Attended");
    if (i >= window) count -= Number(rows[i - window].outcome === "Attended");
    return { day: r.date, value: pct(count, Math.min(i + 1, window))! };
  });
}
export function Home() {
  const { d, t, today } = useStudio();
  const [span, setSpan] = useState(30);
  const all = sorted(t.meetings),
    records = all.filter((m) => trusted(m, today));
  const points = Array.from(
    new Map(
      rolling(records, 20)
        .filter((p) => p.day >= add(today, 1 - span))
        .map((p) => [p.day, { label: short(p.day), value: p.value }]),
    ).values(),
  );
  const study = d.logs.filter(
    (l) => l.date >= monday(today) && l.date <= today,
  );
  const todayRows = all.filter((m) => m.date === today && m.scheduled);
  const next = all.filter((m) => m.date > today && !m.cancel);
  const review = summary(all).review.filter((m) => m.date < today || m.outcome);
  const cards = [
    "Overall attendance",
    "Class attendance",
    "Lab attendance",
  ].map((title, i) => {
    const rows = records.filter(
        (m) => !i || m.kind === (i === 1 ? "Class" : "Lab"),
      ),
      s = summary(rows);
    return {
      title,
      Icon: [Activity, BookOpen, FlaskConical][i],
      value: fmt(s.rate),
      caption: s.t ? s.a + " of " + s.t + " attended" : "No completed sessions",
      values: rolling(rows, rows.length)
        .slice(-32)
        .map((p) => p.value),
    };
  });
  cards.push({
    title: "Study this week",
    Icon: Timer,
    value: duration(sum(study)),
    caption: study.length + " entries · since " + short(monday(today)),
    values: range(add(today, -13), today)
      .filter((s) => d.logs.some((l) => l.date === s))
      .map((s) => sum(d.logs.filter((l) => l.date === s))),
  });
  return (
    <>
      <Page title="Command centre">
        <Quick />
      </Page>
      <div className="metrics">
        {cards.map(({ title, Icon, value, caption, values }, i) => (
          <section key={title} className="metric">
            <div className="row muted">
              <Icon color={colors[i]} />
              {title}
            </div>
            <div className="between">
              <b>{value}</b>
              <Spark values={values} color={colors[i]} />
            </div>
            <small>{caption}</small>
          </section>
        ))}
      </div>
      <div className="home">
        <section className="trend">
          <div className="between">
            <h2>
              <ChartNoAxesCombined />
              Attendance trend
            </h2>
            <select
              aria-label="Trend window"
              value={span}
              onChange={(e) => setSpan(+e.target.value)}
            >
              {[7, 14, 30, 60].map((x) => (
                <option key={x} value={x}>
                  Last {x} days
                </option>
              ))}
            </select>
          </div>
          <div className="legend">
            <span>Rolling 20 sessions</span>
            <span>85% target</span>
          </div>
          <Plot points={points} target={85} name="Rolling attendance" />
        </section>
        <section className="schedule">
          <div className="between">
            <h2>
              <CalendarDays />
              Today’s schedule
            </h2>
            <Link to="timetable">Timetable</Link>
          </div>
          <Sessions rows={todayRows} />
        </section>
        <section className="subjects">
          <div className="between">
            <h2>
              <Layers3 />
              Subject attendance
            </h2>
            <Link to="attendance">All records</Link>
          </div>
          <SubjectStats rows={records} />
        </section>
        <section className="upcoming">
          <div className="between">
            <h2>
              <CalendarClock />
              Up next
            </h2>
            <small>After today</small>
          </div>
          <Sessions dated rows={next.slice(0, 2)} />
          <a
            href="#attendance/review"
            className={"review " + (review.length ? "warn" : "")}
          >
            <TriangleAlert />
            {review.length} unresolved{" "}
            {review.length === 1 ? "record" : "records"}
            <strong>Review →</strong>
          </a>
        </section>
      </div>
    </>
  );
}
