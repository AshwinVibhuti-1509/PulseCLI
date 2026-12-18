import { useEffect, useRef, useState, type FormEvent } from "react";
import { X } from "lucide-react";
import { add, uid, generate, holiday, type Meeting, type Term } from "./domain";
import { useStudio, type Modal, type Change } from "./ui";
function put<T extends { id: string }>(rows: T[], record: T) {
  const i = rows.findIndex((r) => r.id === record.id);
  if (i < 0) rows.push(record);
  else rows[i] = record;
}
export function Editor({ m }: { m: Modal }) {
  const { d, t, today, mode, edit, save, error, busy } = useStudio();
  const ref = useRef<HTMLDialogElement>(null);
  const [repeat, setRepeat] = useState(false);
  useEffect(() => {
    ref.current?.showModal();
  }, []);
  const item = "item" in m ? m.item : undefined,
    meeting =
      m.type === "Session" || m.type === "Attendance" ? m.item : undefined;
  const linked = m.type === "Attendance" && meeting?.scheduled;
  const name =
    m.type === "Subject" || m.type === "Topic" || m.type === "Semester"
      ? m.item?.name
      : undefined;
  const target = mode === "Demo" ? "Local" : "Demo";
  const upcoming = t.from > today ? t.from : t.to < today ? t.to : today;
  const date = meeting?.date ?? ("date" in m ? m.date : undefined) ?? upcoming;
  const requiresSubject =
    (m.type === "Attendance" || m.type === "Session") && !t.subjects.length;
  const needsTopic = m.type === "Study" && !d.topics.length;
  const commit = async (fn: Change) => {
    if (await save(fn)) edit(null);
  };
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const get = (k: string) => String(form.get(k) ?? "").trim();
    const id = item?.id ?? uid(),
      name = get("name");
    if (m.type === "Switch") {
      void save(() => {}, target).then((ok) => ok && edit(null));
      return;
    }
    if (m.type === "Restore") {
      void save(m).then((ok) => ok && edit(null));
      return;
    }
    void commit((data, term) => {
      switch (m.type) {
        case "Semester": {
          const base: Term = m.item || {
            id,
            name,
            subjects: [],
            rules: [],
            meetings: [],
            holidays: [],
            from: "",
            to: "",
          };
          put(data.terms, { ...base, name, from: get("from"), to: get("to") });
          data.selected = id;
          break;
        }
        case "Subject":
          put(term.subjects, { id, name, code: get("code") });
          break;
        case "Topic":
          put(data.topics, { id, name });
          break;
        case "Study":
          put(data.logs, {
            id,
            topic: get("topic"),
            date: get("date"),
            seconds:
              m.item?.source === "Timer"
                ? m.item.seconds
                : Number(get("minutes")) * 60,
            source: m.item?.source || "Manual",
          });
          break;
        case "Holiday":
          holiday(term, get("date"));
          break;
        case "Session":
        case "Attendance": {
          const slot = {
            sub: get("sub"),
            kind: get("kind") as Meeting["kind"],
            date: get("date"),
            start: get("start"),
            end: get("end"),
            room: get("room"),
          };
          if (repeat) {
            generate(term, { ...slot, id, until: get("until") });
            break;
          }
          const row: Meeting =
            linked && meeting
              ? { ...meeting }
              : { ...meeting, ...slot, id, scheduled: m.type === "Session" };
          if (m.type === "Attendance")
            row.outcome = get("outcome") as Meeting["outcome"];
          else {
            delete row.cancel;
            if (term.holidays.includes(row.date))
              throw Error("Choose a date outside holidays.");
          }
          put(term.meetings, row);
          break;
        }
      }
    });
  }
  const title =
    m.type === "Switch"
      ? "Open " + target.toLowerCase() + " workspace"
      : m.type === "Restore"
        ? "Replace " + m.mode.toLowerCase() + " workspace?"
        : m.type === "Holiday"
          ? "Manage holiday"
          : (item
              ? linked && !meeting?.outcome
                ? "Log "
                : "Edit "
              : ["Study", "Attendance"].includes(m.type)
                ? "Log "
                : "Add ") + m.type.toLowerCase();
  const canEditSession =
    m.type === "Session" && (meeting?.outcome || meeting?.cancel);
  return (
    <dialog
      ref={ref}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) edit(null);
      }}
      aria-label={title}
    >
      <form onSubmit={submit}>
        <div className="between">
          <h2>{title}</h2>
          <button
            type="button"
            aria-label="Close"
            disabled={busy}
            onClick={() => edit(null)}
          >
            <X />
          </button>
        </div>
        {requiresSubject || needsTopic ? (
          <>
            <p>
              {requiresSubject
                ? "Create a subject in this semester before recording sessions."
                : "Create a study topic first."}
            </p>
            <button
              type="button"
              onClick={() =>
                edit({ type: requiresSubject ? "Subject" : "Topic" })
              }
            >
              Add {requiresSubject ? "subject" : "topic"}
            </button>
          </>
        ) : (
          <>
            {m.type === "Switch" && (
              <p>
                {target === "Local"
                  ? "Use your own records in a separate workspace."
                  : "Return to the fictional practice workspace."}{" "}
                Both workspaces stay in this browser’s IndexedDB on this site.
                Anyone with this browser profile can read them. Clearing site
                data or browser eviction can erase them. No cloud sync or
                telemetry. Save regular backups. Your current workspace will be
                kept.
              </p>
            )}
            {m.type === "Restore" && (
              <p>
                This will overwrite all {m.mode} semesters, study history and
                timer with {m.data.terms.length} semester(s) and{" "}
                {m.data.logs.length} study entries from the validated backup.
                Running timers include elapsed time since the saved start. This
                cannot be undone.
              </p>
            )}
            {["Semester", "Topic", "Subject"].includes(m.type) && (
              <label>
                Name
                <input
                  name="name"
                  defaultValue={name}
                  required
                  maxLength={80}
                />
              </label>
            )}
            {m.type === "Subject" && (
              <label>
                Subject code
                <input
                  required
                  name="code"
                  maxLength={14}
                  defaultValue={m.item?.code}
                />
              </label>
            )}
            {m.type === "Semester" && (
              <>
                <div className="fields">
                  <label>
                    Starts
                    <input
                      required
                      type="date"
                      name="from"
                      defaultValue={m.item?.from || today}
                    />
                  </label>
                  <label>
                    Ends
                    <input
                      required
                      type="date"
                      name="to"
                      defaultValue={m.item?.to || add(today, 120)}
                    />
                  </label>
                </div>
                <small>
                  Up to 730 days. Existing records and rules must remain inside
                  this window.
                </small>
              </>
            )}
            {m.type === "Holiday" && (
              <>
                <p>
                  Apply a holiday to cancel active sessions on this date.
                  Applying again removes the holiday and restores only holiday
                  cancellations. Recorded outcomes block this change.
                </p>
                <label>
                  Holiday date
                  <input
                    required
                    type="date"
                    name="date"
                    min={t.from}
                    max={t.to}
                    defaultValue={date}
                  />
                </label>
              </>
            )}
            {m.type === "Study" && (
              <>
                <label>
                  Topic
                  <select name="topic" defaultValue={m.item?.topic}>
                    {d.topics.map((x) => (
                      <option key={x.id} value={x.id}>
                        {x.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Study date
                  <input
                    required
                    type="date"
                    name="date"
                    max={today}
                    defaultValue={m.item?.date ?? today}
                  />
                </label>
                {m.item?.source === "Timer" ? (
                  <p>
                    Measured time is locked. You can correct the topic or date.
                  </p>
                ) : (
                  <label>
                    Estimated minutes
                    <input
                      required
                      type="number"
                      name="minutes"
                      min="1"
                      max="1440"
                      defaultValue={(m.item?.seconds || 1800) / 60}
                    />
                  </label>
                )}
              </>
            )}
            {(m.type === "Session" || m.type === "Attendance") && (
              <>
                {linked ? (
                  <p>
                    {t.subjects.find((s) => s.id === meeting?.sub)?.name} ·{" "}
                    {meeting?.kind} · {date} · {meeting?.start}–{meeting?.end}
                  </p>
                ) : (
                  <fieldset disabled={!!canEditSession}>
                    <label>
                      Subject
                      <select
                        name="sub"
                        defaultValue={meeting?.sub}
                        disabled={!!meeting?.rule}
                      >
                        {t.subjects.map((x) => (
                          <option key={x.id} value={x.id}>
                            {x.name}
                          </option>
                        ))}
                      </select>
                    </label>
                    {meeting?.rule && (
                      <>
                        <input type="hidden" name="sub" value={meeting.sub} />
                        <input type="hidden" name="kind" value={meeting.kind} />
                      </>
                    )}
                    <div className="fields">
                      <label>
                        Category
                        <select
                          name="kind"
                          disabled={!!meeting?.rule}
                          defaultValue={meeting?.kind}
                        >
                          <option>Class</option>
                          <option>Lab</option>
                        </select>
                      </label>
                      <label>
                        Date
                        <input
                          required
                          type="date"
                          name="date"
                          min={t.from}
                          max={
                            m.type === "Attendance" && today < t.to
                              ? today
                              : t.to
                          }
                          defaultValue={date}
                        />
                      </label>
                    </div>
                    <div className="fields">
                      <label>
                        Start
                        <input
                          required
                          type="time"
                          name="start"
                          defaultValue={meeting?.start || "09:00"}
                        />
                      </label>
                      <label>
                        End
                        <input
                          required
                          type="time"
                          name="end"
                          defaultValue={meeting?.end || "10:00"}
                        />
                      </label>
                    </div>
                    <label>
                      Room (optional)
                      <input
                        name="room"
                        defaultValue={meeting?.room}
                        maxLength={60}
                      />
                    </label>
                  </fieldset>
                )}
                {m.type === "Attendance" ? (
                  <>
                    <label>
                      Outcome
                      <select
                        name="outcome"
                        defaultValue={meeting?.outcome || ""}
                        required
                      >
                        <option value="" disabled>
                          Choose an outcome
                        </option>
                        <option>Attended</option>
                        <option>Skipped</option>
                        <option>Unresolved</option>
                      </select>
                    </label>
                    {!linked && !item && (
                      <small>
                        For an existing session, select its row in the timetable
                        to log a linked outcome.
                      </small>
                    )}
                  </>
                ) : !item ? (
                  <>
                    <label className="row">
                      <input
                        type="checkbox"
                        checked={repeat}
                        onChange={(e) => setRepeat(e.target.checked)}
                      />
                      Repeat weekly
                    </label>
                    {repeat && (
                      <label>
                        Generate through
                        <input
                          required
                          type="date"
                          name="until"
                          max={t.to}
                          defaultValue={t.to}
                        />
                      </label>
                    )}
                  </>
                ) : (
                  <p>
                    {meeting?.cancel === "Holiday"
                      ? "Remove the holiday to restore this session."
                      : meeting?.outcome
                        ? "Delete the linked outcome before changing the schedule."
                        : meeting?.cancel
                          ? "This session is cancelled."
                          : "Changes affect this occurrence only."}
                  </p>
                )}
                {m.type === "Session" &&
                  meeting &&
                  !meeting.cancel &&
                  date <= today && (
                    <button
                      type="button"
                      onClick={() =>
                        edit({ type: "Attendance", item: meeting })
                      }
                    >
                      {meeting.outcome ? "Edit" : "Log"} attendance
                    </button>
                  )}
                {linked && !meeting?.outcome && (
                  <button
                    type="button"
                    onClick={() => edit({ type: "Session", item: meeting })}
                  >
                    Reschedule or cancel
                  </button>
                )}
              </>
            )}
            {error && (
              <div className="warn" role="alert">
                {error}
              </div>
            )}
            <div className="row actions">
              {((m.type === "Attendance" && meeting?.outcome) ||
                (m.type === "Study" && item) ||
                (m.type === "Topic" && item) ||
                (m.type === "Subject" && item)) && (
                <button
                  type="button"
                  className="danger"
                  onClick={() => {
                    if (
                      confirm(
                        "Delete this " +
                          m.type.toLowerCase() +
                          " record? This cannot be undone.",
                      )
                    )
                      void commit((data, term) => {
                        if (m.type === "Study")
                          data.logs = data.logs.filter(
                            (l) => l.id !== item?.id,
                          );
                        else if (m.type === "Topic") {
                          if (
                            data.logs.some((l) => l.topic === item?.id) ||
                            data.timer?.topic === item?.id
                          )
                            throw Error("Topic is in use.");
                          data.topics = data.topics.filter(
                            (l) => l.id !== item?.id,
                          );
                        } else if (m.type === "Subject") {
                          if (term.meetings.some((l) => l.sub === item?.id))
                            throw Error("Subject is in use.");
                          term.subjects = term.subjects.filter(
                            (l) => l.id !== item?.id,
                          );
                        } else if (linked)
                          delete term.meetings.find(
                            (x) => x.id === meeting?.id,
                          )!.outcome;
                        else
                          term.meetings = term.meetings.filter(
                            (x) => x.id !== meeting?.id,
                          );
                      });
                  }}
                >
                  Delete
                </button>
              )}
              {m.type === "Session" &&
                meeting &&
                !meeting.outcome &&
                meeting.cancel !== "Holiday" && (
                  <button
                    type="button"
                    className="danger"
                    onClick={() => {
                      if (
                        confirm(
                          meeting.cancel
                            ? "Reinstate this session?"
                            : "Cancel this occurrence?",
                        )
                      )
                        void commit((_, term) => {
                          const row = term.meetings.find(
                            (x) => x.id === meeting.id,
                          )!;
                          if (row.cancel) delete row.cancel;
                          else row.cancel = "Cancelled";
                        });
                    }}
                  >
                    {meeting.cancel ? "Reinstate" : "Cancel session"}
                  </button>
                )}
              {!canEditSession && (
                <button className="primary" disabled={busy}>
                  {m.type === "Switch"
                    ? "Open " + target.toLowerCase()
                    : m.type === "Restore"
                      ? "Replace workspace"
                      : repeat
                        ? "Generate sessions"
                        : m.type === "Holiday"
                          ? "Toggle holiday"
                          : "Save"}
                </button>
              )}
            </div>
          </>
        )}
      </form>
    </dialog>
  );
}
