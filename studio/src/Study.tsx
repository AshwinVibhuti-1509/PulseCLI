import { useEffect, useState } from "react";
import { Pause, Play, Square, Plus, Pencil } from "lucide-react";
import {
  checkedElapsed,
  timerProblem,
  elapsed,
  monday,
  duration,
  sum,
  uid,
  day,
} from "./domain";
import { useStudio, Page, Empty, Chip } from "./ui";
export function Study() {
  const { d, save, today, edit, busy } = useStudio(),
    { timer, topics, logs } = d;
  const [chosen, setChosen] = useState("");
  const topic =
    timer?.topic ??
    (topics.some((x) => x.id === chosen) ? chosen : topics[0]?.id);
  const [clock, tick] = useState(Date.now);
  useEffect(() => {
    if (timer && timer.since !== null) {
      const id = setInterval(() => tick(Date.now()), 300);
      return () => clearInterval(id);
    }
  }, [timer]);
  const problem = timerProblem(timer);
  const seconds =
    timer && !problem ? Math.floor(elapsed(timer, clock) / 1000) : 0;
  return (
    <>
      <Page title="Study tracker">
        <button onClick={() => edit({ type: "Topic" })}>
          <Plus />
          Add topic
        </button>
        <button className="primary" onClick={() => edit({ type: "Study" })}>
          <Plus />
          Log study
        </button>
      </Page>
      <div className="split">
        <section>
          <h2>Session timer</h2>
          <select
            aria-label="Timer topic"
            value={topic || ""}
            onChange={(e) => setChosen(e.target.value)}
            disabled={!!timer}
          >
            {!topics.length && <option value="">Add a topic to start</option>}
            {topics.map((x) => (
              <option key={x.id} value={x.id}>
                {x.name}
              </option>
            ))}
          </select>
          {problem ? (
            <p className="warn" role="alert">
              {problem} No study time was logged. Check the system clock or
              discard this timer to start again. Saved records are unchanged.
            </p>
          ) : (
            <div className="clock">
              {[
                Math.floor(seconds / 3600),
                Math.floor(seconds / 60) % 60,
                seconds % 60,
              ]
                .map((n) => String(n).padStart(2, "0"))
                .join(":")}
            </div>
          )}
          <div className="row">
            {!timer ? (
              <button
                className="primary"
                disabled={busy || !topic}
                onClick={() =>
                  save((data) => {
                    data.timer = { since: Date.now(), elapsed: 0, topic };
                  })
                }
              >
                <Play />
                Start
              </button>
            ) : (
              <>
                <button
                  disabled={busy || !!problem}
                  onClick={() =>
                    save((data) => {
                      data.timer =
                        timer.since === null
                          ? { ...timer, since: Date.now() }
                          : {
                              ...timer,
                              since: null,
                              elapsed: checkedElapsed(timer),
                            };
                    })
                  }
                >
                  {timer.since === null ? (
                    <>
                      <Play />
                      Resume
                    </>
                  ) : (
                    <>
                      <Pause />
                      Pause
                    </>
                  )}
                </button>
                <button
                  className="primary"
                  disabled={busy || seconds < 1}
                  onClick={() =>
                    save((data) => {
                      data.logs.push({
                        id: uid(),
                        date: day(),
                        seconds: Math.floor(checkedElapsed(timer) / 1000),
                        topic,
                        source: "Timer",
                      });
                      data.timer = null;
                    })
                  }
                >
                  <Square />
                  Finish
                </button>
                <button
                  disabled={busy}
                  onClick={() => {
                    if (confirm("Discard this timer?"))
                      void save((data) => {
                        data.timer = null;
                      });
                  }}
                >
                  Discard
                </button>
              </>
            )}
          </div>
          <p>
            Running timers include time away. Finished sessions count on the
            finish date.
          </p>
        </section>
        <section>
          <h2>All topics · across semesters</h2>
          <div className="row">
            <strong>Today</strong>
            <code>{duration(sum(logs.filter((l) => l.date === today)))}</code>
            <strong>This week</strong>
            <code>
              {duration(
                sum(
                  logs.filter(
                    (l) => l.date >= monday(today) && l.date <= today,
                  ),
                ),
              )}
            </code>
          </div>
          <p>Topics</p>
          <div className="row">
            {topics.map((x) => (
              <button
                key={x.id}
                onClick={() => edit({ type: "Topic", item: x })}
              >
                {x.name}
                <Pencil />
              </button>
            ))}
          </div>
        </section>
      </div>
      <section>
        <h2>Study history</h2>
        {!logs.length && <Empty>No study logged yet.</Empty>}
        {[...logs]
          .reverse()
          .sort((a, b) => b.date.localeCompare(a.date))
          .map((l) => (
            <button
              key={l.id}
              className="session"
              onClick={() => edit({ type: "Study", item: l })}
            >
              <code>{l.date}</code>
              <strong>{topics.find((x) => x.id === l.topic)?.name}</strong>
              <Chip value={l.source} />
              <code>{duration(l.seconds)}</code>
              <Pencil />
            </button>
          ))}
      </section>
    </>
  );
}
