import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  LayoutDashboard,
  CalendarDays,
  ClipboardCheck,
  ChartSpline,
  Hourglass,
  ChartColumn,
  SquareTerminal,
  Database,
  Blocks,
  PanelLeft,
  CalendarRange,
  Plus,
  Pencil,
  FlaskConical,
  ShieldCheck,
  X,
  Clock3,
  HardDrive,
} from "lucide-react";
import { day, timerProblem } from "./domain";
import {
  transact,
  assertRestoreTarget,
  type RestoreRequest,
  type Snapshot,
  type Mode,
} from "./store";
import { Context, type Modal, type Change } from "./ui";
import { Editor } from "./Editor";
import { Attendance, Timetable } from "./Attendance";
import { Study } from "./Study";
import { Home } from "./Home";
import { Forecast } from "./Forecast";
import { Analytics } from "./Analytics";
import { DataTools, Engineering, Terminal } from "./Tools";
import "./style.css";
const pages = [
  ["home", "Command centre", LayoutDashboard, Home],
  ["attendance", "Attendance", ClipboardCheck, Attendance],
  ["timetable", "Timetable", CalendarDays, Timetable],
  ["forecast", "Forecast lab", ChartSpline, Forecast],
  ["study", "Study tracker", Hourglass, Study],
  ["analytics", "Analytics", ChartColumn, Analytics],
  ["terminal", "Terminal", SquareTerminal, Terminal],
  ["data", "Data & recovery", Database, DataTools],
  ["engineering", "Engineering", Blocks, Engineering],
] as const;
function App() {
  const [snapshot, set] = useState<Snapshot>(),
    [error, fail] = useState(""),
    [modal, open] = useState<Modal | null>(null),
    [hash, navigate] = useState(location.hash),
    [small, collapse] = useState(false),
    [mobile, toggle] = useState(false),
    [today, date] = useState(day),
    [busy, lock] = useState(false);
  const [notice, notify] = useState("");
  const content = useRef<HTMLElement>(null);
  useEffect(() => {
    transact()
      .then(set)
      .catch((e) =>
        fail(
          "Storage unavailable. No data replaced. Enable IndexedDB and reload. " +
            e,
        ),
      );
    const change = () => {
      navigate(location.hash);
      open(null);
      toggle(false);
      window.scrollTo(0, 0);
      content.current?.scrollTo(0, 0);
      content.current?.focus();
    };
    window.addEventListener("hashchange", change);
    const id = setInterval(() => date(day()), 10000);
    return () => {
      window.removeEventListener("hashchange", change);
      clearInterval(id);
    };
  }, []);
  useEffect(() => {
    const timer = setTimeout(() => notify(""), 2200);
    return () => clearTimeout(timer);
  }, [notice]);
  if (!snapshot)
    return <section role="alert">{error || "Opening workspace…"}</section>;
  const root = snapshot,
    mode = root.mode,
    d = root[mode],
    t = d.terms.find((x) => x.id === d.selected)!;
  const edit = (m: Modal | null) => {
    fail("");
    open(m);
  };
  async function save(change: Change | RestoreRequest, switchTo?: Mode) {
    if (busy) return false;
    fail("");
    lock(true);
    try {
      let updated: Snapshot | RestoreRequest;
      if (typeof change === "function") {
        const data = structuredClone(d);
        change(
          data,
          data.terms.find((x) => x.id === t.id)!,
        );
        updated = { ...root, [mode]: data, mode: switchTo ?? mode };
      } else {
        assertRestoreTarget(change, root);
        updated = change;
      }
      try {
        set(await transact(updated));
      } catch (err) {
        throw Error("Save failed. Previous data retained. " + err);
      }
      notify("Saved in this browser");
      return true;
    } catch (err) {
      fail(err instanceof Error ? err.message : String(err));
      return false;
    } finally {
      lock(false);
    }
  }
  const [route, , , View] =
    pages.find(([id]) => id === hash.slice(1).split("/")[0]) || pages[0];
  return (
    <Context.Provider
      value={{
        d,
        t,
        today,
        mode,
        rev: root.rev,
        dialogOpen: !!modal,
        save,
        edit,
        error,
        busy,
      }}
    >
      <div
        className={
          "shell " + (small ? "collapsed " : "") + (mobile ? "mobile" : "")
        }
        onKeyDown={(e) => {
          if (e.key === "Escape") toggle(false);
        }}
      >
        {mobile && (
          <button
            className="scrim"
            aria-label="Close navigation"
            onClick={() => toggle(false)}
          />
        )}
        <aside>
          <a
            className="brand"
            href="#home"
            aria-label="PulseCLI Studio"
            onClick={() => toggle(false)}
          >
            <img alt="" src="./pulse.svg" />
            <span>
              PulseCLI <em>Studio</em>
            </span>
          </a>
          <nav aria-label="Workspaces">
            {pages.map(([id, title, Icon], i) => (
              <div key={id}>
                {[0, 6].includes(i) && (
                  <div className="group">{i ? "Tools" : "Workspace"}</div>
                )}
                <a
                  href={"#" + id}
                  onClick={() => toggle(false)}
                  title={title}
                  aria-label={title}
                  aria-current={route === id ? "page" : undefined}
                >
                  <Icon />
                  <span>{title}</span>
                  {id === "study" && d.timer && <Clock3 />}
                </a>
              </div>
            ))}
          </nav>
          <div className="foot">
            <ShieldCheck />
            <span>
              Stored locally<small>PulseCLI Studio · 1.0 RC2</small>
            </span>
          </div>
        </aside>
        <div className="body">
          <div className="top">
            <button
              className="plain toggle"
              aria-label="Toggle navigation"
              aria-expanded={window.innerWidth <= 900 ? mobile : !small}
              onClick={() =>
                window.innerWidth <= 900 ? toggle(!mobile) : collapse(!small)
              }
            >
              <PanelLeft />
            </button>
            <div className="divider" />
            <CalendarRange className="semesterIcon" />
            <select
              aria-label="Selected semester"
              value={d.selected}
              onChange={(e) => {
                const id = e.target.value;
                void save((data) => {
                  data.selected = id;
                });
              }}
            >
              {d.terms.map((x) => (
                <option key={x.id} value={x.id}>
                  {x.name}
                </option>
              ))}
            </select>
            <button
              className="plain"
              aria-label="Edit semester"
              title="Edit semester"
              onClick={() => edit({ type: "Semester", item: t })}
            >
              <Pencil />
            </button>
            <button
              className="plain"
              aria-label="Add semester"
              title="Add semester"
              onClick={() => edit({ type: "Semester" })}
            >
              <Plus />
            </button>
            <div className="spacer" />
            <span className="date">
              {new Date(today + "T12:00:00").toLocaleDateString("en-GB", {
                weekday: "short",
                day: "numeric",
                month: "short",
                year: "numeric",
              })}
            </span>
            <button
              className={"mode " + mode}
              title="Switch workspace"
              onClick={() => edit({ type: "Switch" })}
            >
              {mode === "Demo" ? <FlaskConical /> : <HardDrive />}
              {mode} <span>{mode === "Demo" ? "mode" : "workspace"}</span>
            </button>
          </div>
          <main ref={content} tabIndex={0}>
            <div className="wrap">
              <small className="mobileDate">{today}</small>
              {route !== "study" && timerProblem(d.timer) && (
                <div role="alert" className="warn between">
                  {timerProblem(d.timer)} No time logged.
                  <a className="link" href="#study">
                    Review timer
                  </a>
                </div>
              )}
              {error && !modal && (
                <div className="warn between" role="alert">
                  {error}
                  <button onClick={() => fail("")} aria-label="Dismiss">
                    <X />
                  </button>
                </div>
              )}
              <View key={JSON.stringify([mode, t.id, hash])} />
            </div>
          </main>
        </div>
        {modal && <Editor key={modal.type} m={modal} />}
        {notice && (
          <div className="toast" role="status">
            {notice}
          </div>
        )}
      </div>
    </Context.Provider>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
if (import.meta.env.PROD && "serviceWorker" in navigator)
  navigator.serviceWorker
    .register("./sw.js")
    .catch(() => console.warn("Offline cache unavailable."));
