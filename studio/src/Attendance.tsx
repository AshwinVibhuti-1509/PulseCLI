import { useState } from "react";
import { Plus, Pencil, ChevronLeft, ChevronRight } from "lucide-react";
import {
  summary,
  sorted,
  fmt,
  add,
  monday,
  range,
  short,
  state,
  weekday,
} from "./domain";
import { Page, useStudio, Sessions, Filters, Chip, Empty } from "./ui";
export function Attendance() {
  const { t, today, edit } = useStudio();
  const [limit, show] = useState(30);
  const [tab, setTab] = useState(
    location.hash.endsWith("/review") ? "Review" : "History",
  );
  const [sub, setSub] = useState(""),
    [kind, setKind] = useState(""),
    [on, setOn] = useState("");
  const filtered = sorted(
    t.meetings.filter(
      (m) =>
        (!sub || m.sub === sub) &&
        (!kind || m.kind === kind) &&
        (!on || m.date === on),
    ),
  ).reverse();
  const { review, a, t: total, rate } = summary(filtered, today);
  const listing =
    tab === "Review" ? review : filtered.filter((m) => m.date <= today);
  return (
    <>
      <Page title="Attendance">
        <button onClick={() => edit({ type: "Subject" })}>
          <Plus />
          Add subject
        </button>
        <button
          className="primary"
          onClick={() => edit({ type: "Attendance" })}
        >
          <Plus />
          Log attendance
        </button>
      </Page>
      <div className="tabs">
        {["History", "Review", "Subjects"].map((x) => (
          <button key={x} aria-pressed={x === tab} onClick={() => setTab(x)}>
            {x}
          </button>
        ))}
      </div>
      {tab === "Subjects" ? (
        <section>
          <div className="between">
            <h2>{t.name}</h2>
            <button onClick={() => edit({ type: "Semester", item: t })}>
              Edit semester
            </button>
          </div>
          {t.subjects.map((s) => (
            <button
              className="session"
              key={s.id}
              onClick={() => edit({ type: "Subject", item: s })}
            >
              <code>{s.code}</code>
              <strong>{s.name}</strong>
              <Pencil />
            </button>
          ))}
          {!t.subjects.length && <Empty>Add your first subject above.</Empty>}
        </section>
      ) : (
        <section>
          <div className="row">
            <Filters {...{ sub, setSub, kind, setKind }} />
            <input
              type="date"
              aria-label="Filter date"
              value={on}
              onChange={(e) => setOn(e.target.value)}
            />
            <button
              onClick={() => {
                setSub("");
                setKind("");
                setOn("");
              }}
            >
              Clear
            </button>
          </div>
          <p>
            {a} / {total} trusted · {fmt(rate)} · {review.length} pending or
            unresolved. Only attended and skipped count. Select a row to log or
            correct it.
          </p>
          <Sessions dated rows={listing.slice(0, limit)} />
          {listing.length > limit && (
            <button onClick={() => show(limit + 30)}>
              Show more · {listing.length - limit} remaining
            </button>
          )}
        </section>
      )}
    </>
  );
}
export function Timetable() {
  const { t, today, edit } = useStudio();
  const [focus, setFocus] = useState(
      today >= t.from && today <= t.to ? today : t.from,
    ),
    [view, setView] = useState("Week");
  const dates =
    view === "Week" ? range(monday(focus), add(monday(focus), 6)) : [focus];
  const rows = sorted(t.meetings.filter((m) => m.scheduled));
  const step = view === "Week" ? 7 : 1;
  return (
    <>
      <Page title="Timetable">
        <button onClick={() => edit({ type: "Holiday", date: focus })}>
          Holiday
        </button>
        <button
          className="primary"
          onClick={() => edit({ type: "Session", date: focus })}
        >
          <Plus />
          Add session
        </button>
      </Page>
      <section>
        <div className="between">
          <div className="row">
            <button
              aria-label="Previous"
              onClick={() => setFocus(add(focus, -step))}
            >
              <ChevronLeft />
            </button>
            <input
              aria-label="Calendar date"
              type="date"
              value={focus}
              min="1900-01-01"
              max="9998-12-31"
              onChange={(e) => {
                if (e.target.value && e.target.validity.valid)
                  setFocus(e.target.value);
              }}
            />
            <button
              aria-label="Next"
              onClick={() => setFocus(add(focus, step))}
            >
              <ChevronRight />
            </button>
            <button onClick={() => setFocus(today)}>Today</button>
          </div>
          <div className="tabs">
            {["Week", "Day", "Rules"].map((v) => (
              <button
                key={v}
                aria-pressed={view === v}
                onClick={() => setView(v)}
              >
                {v}
              </button>
            ))}
          </div>
        </div>
        <p>
          {t.from} – {t.to} ·{" "}
          {t.rules.length
            ? t.rules.length + " weekly rules fully generated for their ranges"
            : "No weekly rules"}{" "}
          · {rows.filter((m) => !m.cancel).length} active sessions. Select a
          session for details and attendance.
        </p>
        {view === "Rules" ? (
          <>
            {t.rules.map((r) => (
              <p key={r.id}>
                {t.subjects.find((s) => s.id === r.sub)?.name} · {r.kind} ·
                weekly from {r.date} through {r.until} · {r.start}–{r.end} ·{" "}
                {r.room}
              </p>
            ))}
            {!t.rules.length && (
              <Empty>Use Add session and select Repeat weekly.</Empty>
            )}
          </>
        ) : (
          <div className={view === "Week" ? "week" : ""}>
            {dates.map((s) => (
              <div className={s === today ? "current" : ""} key={s}>
                <button
                  className="day"
                  onClick={() => {
                    setFocus(s);
                    setView("Day");
                  }}
                >
                  {
                    ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][
                      weekday(s)
                    ]
                  }{" "}
                  · {short(s)}
                </button>
                {t.holidays.includes(s) && (
                  <button onClick={() => edit({ type: "Holiday", date: s })}>
                    Holiday
                  </button>
                )}
                {rows
                  .filter((m) => m.date === s)
                  .map((m) => (
                    <button
                      key={m.id}
                      className={"slot " + m.kind}
                      onClick={() => edit({ type: "Session", item: m })}
                    >
                      <code>
                        {m.start}–{m.end}
                      </code>
                      <strong>
                        {t.subjects.find((x) => x.id === m.sub)?.name}
                      </strong>
                      <small>
                        {m.kind} · {m.room}
                      </small>
                      <Chip value={state(m, today)} />
                    </button>
                  ))}
                {s >= t.from && s <= t.to && (
                  <button
                    className="day"
                    aria-label={"Add session " + s}
                    onClick={() => edit({ type: "Session", date: s })}
                  >
                    <Plus />
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </section>
    </>
  );
}
