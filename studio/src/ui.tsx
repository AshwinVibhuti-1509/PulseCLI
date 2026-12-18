import { createContext, useContext, type ReactNode } from "react";
import { Plus, Timer, ArrowUpRight, ClipboardCheck } from "lucide-react";
import {
  state,
  fmt,
  summary,
  type Term,
  type Data,
  type Subject,
  type Meeting,
  type Log,
} from "./domain";
import type { Mode, RestoreRequest } from "./store";
import { safety } from "./math";
export type Modal =
  | { type: "Semester"; item?: Term }
  | { type: "Subject"; item?: Subject }
  | { type: "Attendance" | "Session"; item?: Meeting; date?: string }
  | { type: "Study"; item?: Log }
  | { type: "Topic"; item?: Data["topics"][number] }
  | { type: "Holiday"; date: string }
  | { type: "Switch" }
  | RestoreRequest;
export type Change = (data: Data, term: Term) => void;
export const Context = createContext<{
  d: Data;
  t: Term;
  mode: Mode;
  rev: number;
  dialogOpen: boolean;
  today: string;
  edit: (m: Modal | null) => void;
  save: (fn: Change | RestoreRequest, mode?: Mode) => Promise<boolean>;
  error: string;
  busy: boolean;
} | null>(null);
export const useStudio = () => useContext(Context)!;
export const colors = [
  "#34d399",
  "#76acff",
  "#b59aff",
  "#fbbf24",
  "#fb819b",
  "#67e8f9",
];
export function Link({ to, children }: { to: string; children: ReactNode }) {
  return (
    <a className="link" href={"#" + to}>
      {children}
      <ArrowUpRight size={15} />
    </a>
  );
}
export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}
export function Page({
  title,
  children,
}: {
  title: string;
  children?: ReactNode;
}) {
  return (
    <header className="page">
      <h1>{title}</h1>
      <div className="row">{children}</div>
    </header>
  );
}
export function Quick() {
  const { edit } = useStudio();
  return (
    <>
      <button onClick={() => edit({ type: "Study" })}>
        <Timer />
        Log study
      </button>
      <button className="primary" onClick={() => edit({ type: "Attendance" })}>
        <Plus />
        Log attendance
      </button>
    </>
  );
}
export function Chip({ value }: { value: string }) {
  return <span className={"chip " + value.split(" ")[0]}>{value}</span>;
}
export function SubjectStats({
  rows,
  target = 85,
}: {
  rows: Meeting[];
  target?: number;
}) {
  const { t } = useStudio();
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            <th>Subject</th>
            <th>Attended</th>
            <th>Rate</th>
            <th>vs {target}%</th>
          </tr>
        </thead>
        <tbody>
          {t.subjects.map((s, i) => {
            const {
              a,
              t: total,
              rate,
            } = summary(rows.filter((m) => m.sub === s.id));
            const ok = safety(a, total, target).skips_available !== null;
            return (
              <tr key={s.id}>
                <td>
                  <span
                    className="mark"
                    style={{ background: colors[i % 6] }}
                  />
                  {s.name}
                </td>
                <td>
                  {a} / {total}
                </td>
                <td>
                  <div className="row">
                    <meter
                      min={0}
                      max={100}
                      value={rate || 0}
                      aria-label={s.name + " attendance"}
                      style={
                        { "--color": colors[i % 6] } as React.CSSProperties
                      }
                    />
                    {fmt(rate)}
                  </div>
                </td>
                <td>
                  <Chip
                    value={
                      rate === null ? "No data" : ok ? "On track" : "Below"
                    }
                  />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {!t.subjects.length && (
        <Empty>Add a subject under Attendance to get started.</Empty>
      )}
    </div>
  );
}
export function Sessions({
  rows,
  dated = false,
}: {
  rows: Meeting[];
  dated?: boolean;
}) {
  const { t, edit, today } = useStudio();
  return (
    <div className="list">
      {rows.map((m) => {
        const i = t.subjects.findIndex((s) => s.id === m.sub),
          can = m.date <= today && !m.cancel;
        return (
          <button
            key={m.id}
            className="session"
            onClick={() =>
              edit({ type: can ? "Attendance" : "Session", item: m })
            }
          >
            <span className="times">
              {dated && <small>{m.date}</small>}
              {m.start}
              <small>{m.end}</small>
            </span>
            <span
              className="sessionText"
              style={{ borderColor: colors[i % 6] }}
            >
              <strong>{t.subjects[i].name}</strong>
              <small>
                {m.kind}
                {m.room ? " · " + m.room : ""}
              </small>
            </span>
            <Chip value={state(m, today)} />
            {can && <ClipboardCheck size={16} />}
          </button>
        );
      })}
      {!rows.length && <Empty>No sessions here.</Empty>}
    </div>
  );
}
export function Filters({
  sub,
  setSub,
  kind,
  setKind,
}: {
  sub: string;
  setSub: (s: string) => void;
  kind: string;
  setKind: (s: string) => void;
}) {
  const { t } = useStudio();
  return (
    <>
      <select
        aria-label="Filter subject"
        value={sub}
        onChange={(e) => setSub(e.target.value)}
      >
        <option value="">All subjects</option>
        {t.subjects.map((s) => (
          <option value={s.id} key={s.id}>
            {s.name}
          </option>
        ))}
      </select>
      <select
        aria-label="Filter category"
        value={kind}
        onChange={(e) => setKind(e.target.value)}
      >
        <option value="">Class + Lab</option>
        <option>Class</option>
        <option>Lab</option>
      </select>
    </>
  );
}
