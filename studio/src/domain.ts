import { z } from "zod";
export const uid = () => crypto.randomUUID();
export const day = (d = new Date()) =>
  [
    d.getFullYear(),
    String(d.getMonth() + 1).padStart(2, "0"),
    String(d.getDate()).padStart(2, "0"),
  ].join("-");
export const date = (s: string) => new Date(s + "T00:00:00Z");
export const add = (s: string, n: number) =>
  new Date(+date(s) + 86400000 * n).toISOString().slice(0, 10);
export const weekday = (s: string) => (date(s).getUTCDay() + 6) % 7;
export const monday = (s: string) => add(s, -weekday(s));
export const short = (s: string) =>
  date(s).toLocaleDateString("en-GB", {
    timeZone: "UTC",
    month: "short",
    day: "numeric",
  });
export function period(s: string, unit: string) {
  if (unit === "Monthly") return s.slice(0, 7);
  if (unit !== "Weekly") return s;
  const m = monday(s),
    y = add(m, 3).slice(0, 4);
  return (
    y +
    "-W" +
    String(1 + (+date(m) - +date(monday(y + "-01-04"))) / 604800000).padStart(
      2,
      "0",
    )
  );
}
export function range(start: string, end: string) {
  const count = (+date(end) - +date(start)) / 86400000 + 1;
  if (count < 1 || count > 730 || !Number.isInteger(count))
    throw Error("Use a valid date range of 1–730 days.");
  return Array.from({ length: count }, (_, i) => add(start, i));
}
const id = z.string().regex(/^[a-zA-Z0-9_-]{1,80}$/),
  name = z
    .string()
    .min(1)
    .max(80)
    .refine((v) => v === v.trim() && !/[\p{Cc}]/u.test(v)),
  iso = z.iso
    .date()
    .min(10)
    .refine((s) => s >= "1900-01-01" && s <= "9998-12-31"),
  time = z.iso.time({ precision: -1 });
const named = { id, name },
  slot = {
    sub: id,
    kind: z.enum(["Class", "Lab"]),
    date: iso,
    start: time,
    end: time,
    room: z.string().max(60),
  };
const meeting = z.strictObject({
  ...slot,
  id,
  scheduled: z.boolean(),
  rule: id.optional(),
  origin: iso.optional(),
  cancel: z.enum(["Holiday", "Cancelled"]).optional(),
  outcome: z.enum(["Attended", "Skipped", "Unresolved"]).optional(),
});
const rule = z.strictObject({ ...slot, id, until: iso });
const term = z.strictObject({
  ...named,
  from: iso,
  to: iso,
  subjects: z.array(
    z.strictObject({ ...named, code: name.refine((v) => v.length <= 14) }),
  ),
  meetings: z.array(meeting).max(20000),
  rules: z.array(rule),
  holidays: z.array(iso),
});
const study = z.strictObject({
  id,
  topic: id,
  date: iso,
  seconds: z.int().min(1).max(31536000),
  source: z.enum(["Timer", "Manual"]),
});
const maxTimerMs = 365 * 86400000;
const schema = z.strictObject({
  version: z.literal(1),
  selected: id,
  terms: z.array(term),
  topics: z.array(z.strictObject(named)),
  logs: z.array(study),
  timer: z
    .strictObject({
      topic: id,
      elapsed: z.int().min(0).max(maxTimerMs),
      since: z.int().nonnegative().nullable(),
    })
    .nullable(),
});
export type Data = z.infer<typeof schema>;
export type Term = z.infer<typeof term>;
export type Meeting = z.infer<typeof meeting>;
export type Rule = z.infer<typeof rule>;
export type Log = z.infer<typeof study>;
export type Subject = Term["subjects"][number];
export const blank = (): Data => ({
  version: 1,
  selected: "initial",
  terms: [
    {
      id: "initial",
      name: "Semester 1",
      from: add(day(), -30),
      to: add(day(), 120),
      subjects: [],
      meetings: [],
      rules: [],
      holidays: [],
    },
  ],
  logs: [],
  topics: [],
  timer: null,
});
function unique(items: string[], label: string) {
  if (
    new Set(items.map((v) => v.normalize("NFKC").toLowerCase())).size !==
    items.length
  )
    throw Error(
      "Duplicate " + label + ". Choose a different name, code or time.",
    );
}
export const elapsed = (timer: NonNullable<Data["timer"]>, now = Date.now()) =>
  timer.elapsed + (timer.since === null ? 0 : Math.max(0, now - timer.since));
export function timerProblem(timer: Data["timer"], now = Date.now()) {
  if (!timer || timer.since === null) return null;
  if (timer.since > now) return "Timer start is ahead of the system clock.";
  if (elapsed(timer, now) > maxTimerMs) return "Timer exceeds 365 days.";
  return null;
}
export function checkedElapsed(
  timer: NonNullable<Data["timer"]>,
  now = Date.now(),
) {
  const problem = timerProblem(timer, now);
  if (problem) throw Error(problem);
  return elapsed(timer, now);
}

// Only an unchanged timer already on disk may be carried through a clock anomaly.
// Imports and newly changed timers always use strict validation.
export function validate(
  input: unknown,
  today = day(),
  existing?: Data["timer"],
): Data {
  const parsed = schema.safeParse(input);
  if (!parsed.success) {
    const issue = parsed.error.issues[0];
    throw Error(
      "Invalid Studio v1 data at " +
        issue.path.join(".") +
        ". " +
        issue.message,
    );
  }
  const d = parsed.data;
  if (!d.terms.some((t) => t.id === d.selected))
    throw Error("Missing selected semester.");
  const ids = [...d.terms, ...d.topics, ...d.logs];
  unique(
    ids.map((i) => i.id),
    "ID",
  );
  unique(
    d.terms.map((t) => t.name),
    "semester",
  );
  unique(
    d.topics.map((t) => t.name),
    "topic",
  );
  const topics = new Set(d.topics.map((t) => t.id));
  for (const l of d.logs)
    if (l.source === "Manual" && (l.seconds % 60 !== 0 || l.seconds > 86400))
      throw Error("Manual study requires 1–1440 whole minutes.");
  for (const l of d.logs)
    if (!topics.has(l.topic) || l.date > today)
      throw Error("Study needs an existing topic and a date through today.");
  if (d.timer) {
    if (!topics.has(d.timer.topic)) throw Error("Check timer topic.");
    if (
      existing?.topic !== d.timer.topic ||
      existing.since !== d.timer.since ||
      existing.elapsed !== d.timer.elapsed
    )
      checkedElapsed(d.timer);
  }
  const allIds = ids.map((i) => i.id);
  for (const t of d.terms) {
    range(t.from, t.to);
    allIds.push(...[...t.subjects, ...t.meetings, ...t.rules].map((i) => i.id));
    const inside = (s: string) => s >= t.from && s <= t.to;
    unique(t.holidays, "holiday");
    if (!t.holidays.every(inside)) throw Error("Holiday outside semester.");
    unique(
      t.subjects.map((s) => s.name),
      "subject",
    );
    unique(
      t.subjects.map((s) => s.code),
      "code",
    );
    const subjects = new Set(t.subjects.map((s) => s.id));
    for (const m of [...t.meetings, ...t.rules]) {
      if (!subjects.has(m.sub) || !inside(m.date))
        throw Error("Keep subjects and dates within the original semester.");
      if (m.end <= m.start)
        throw Error("End time must follow start time on the same day.");
    }
    const key = (m: Meeting) =>
      [m.sub, m.kind, m.date, m.start, m.end].join("|");
    unique(t.meetings.filter((m) => !m.cancel).map(key), "active session");
    const expected = new Set<string>();
    for (const r of t.rules) {
      if (!inside(r.until)) throw Error("Rule ends outside the semester.");
      for (const s of range(r.date, r.until).filter((_, i) => i % 7 === 0)) {
        expected.add([r.id, s, r.sub, r.kind].join("|"));
        if (expected.size > t.meetings.length)
          throw Error(
            "Weekly generation incomplete. Restore a complete backup.",
          );
      }
    }
    for (const m of t.meetings) {
      if (
        (m.origin || m.rule) &&
        (!m.scheduled ||
          !expected.delete([m.rule, m.origin, m.sub, m.kind].join("|")))
      )
        throw Error("Invalid weekly occurrence link.");
      if (!m.scheduled && (!m.outcome || m.cancel))
        throw Error("Manual attendance requires an outcome.");
      if (m.outcome && (m.cancel || m.date > today))
        throw Error("Only record attendance through today on active sessions.");
      if (t.holidays.includes(m.date) ? !m.cancel : m.cancel === "Holiday")
        throw Error("Check holiday and session dates.");
    }
    if (expected.size)
      throw Error("Weekly generation incomplete. Restore a complete backup.");
  }
  unique(allIds, "record ID");
  return d;
}
export function generate(t: Term, rule: Rule, makeId: () => string = uid) {
  t.rules.push(rule);
  const { until, ...base } = rule;
  for (const s of range(rule.date, until).filter((_, i) => i % 7 === 0)) {
    t.meetings.push({
      ...base,
      id: makeId(),
      date: s,
      rule: rule.id,
      origin: s,
      scheduled: true,
      cancel: t.holidays.includes(s) ? "Holiday" : undefined,
    });
  }
}
export function holiday(t: Term, s: string) {
  const remove = t.holidays.includes(s);
  t.holidays = remove ? t.holidays.filter((x) => x !== s) : [...t.holidays, s];
  for (const m of t.meetings.filter((m) => m.date === s)) {
    if (m.outcome)
      throw Error(
        "This date has recorded outcomes. Resolve those records first.",
      );
    if (remove && m.cancel === "Holiday") delete m.cancel;
    if (!remove && !m.cancel) m.cancel = "Holiday";
  }
}
export const state = (m: Meeting, today = day()) =>
  m.cancel ||
  m.outcome ||
  (m.date < today ? "Unresolved" : m.date === today ? "Pending" : "Scheduled");
export const trusted = (m: Meeting, today = day()) =>
  !m.cancel &&
  m.date <= today &&
  (m.outcome === "Attended" || m.outcome === "Skipped");
export const pct = (a: number, t: number) => (t ? (a * 100) / t : null);
export const fmt = (n: number | null) =>
  n === null ? "—" : n.toFixed(1) + "%";
export const duration = (s: number) =>
  Math.floor(s / 3600) +
  "h " +
  Math.floor((s % 3600) / 60) +
  "m" +
  (s % 60 ? " " + (s % 60) + "s" : "");
export const sum = (logs: Log[]) => logs.reduce((a, b) => a + b.seconds, 0);
export const sorted = (rows: Meeting[]) =>
  [...rows].sort((a, b) => (a.date + a.start).localeCompare(b.date + b.start));
export function summary(rows: Meeting[], today = day()) {
  const records = rows.filter((m) => trusted(m, today));
  const a = records.filter((m) => m.outcome === "Attended").length,
    t = records.length;
  const n = rows.filter(
    (m) => m.scheduled && !m.cancel && !m.outcome && m.date > today,
  ).length;
  const review = rows.filter(
    (m) => !m.cancel && !trusted(m, today) && m.date <= today,
  );
  return { a, t, n, review, rate: pct(a, t) };
}
export function demo(today = day()) {
  const d = blank(),
    t = d.terms[0];
  t.name = "Semester 4";
  t.from = add(monday(today), -8 * 7);
  t.to = add(monday(today), 55);
  t.subjects = [
    "Data Structures",
    "Computer Networks",
    "Linear Algebra",
    "Operating Systems",
    "Digital Electronics",
  ].map((name, i) => ({
    id: "s" + i,
    name,
    code: ["CS201", "CS204", "MA202", "CS206", "EC203"][i],
  }));
  let serial = 0;
  const next = () => "d" + ++serial;
  for (let i = 0; i < 7; i++)
    for (let j = 0; j < 4; j++) {
      const k = (i * 2 + j) % 5;
      generate(
        t,
        {
          id: next(),
          sub: "s" + k,
          kind: j === 2 ? "Lab" : "Class",
          date: add(t.from, i),
          until: t.to,
          start: ["09:00", "10:30", "13:00", "15:30"][j],
          end: ["10:00", "11:30", "15:00", "16:30"][j],
          room: ["Hall A2", "Room 304", "Lab 02", "Hall B1"][j],
        },
        next,
      );
    }
  const past = sorted(t.meetings).filter((m) => m.date < today);
  let seed = 32;
  past.forEach((m, i) => {
    seed = (seed * 16807) % 2147483647;
    if (i === past.length - 1) return;
    m.outcome =
      seed / 2147483647 <
      [0.95, 0.87, 0.76, 0.9, 0.82][Number(m.sub[1])] +
        (m.kind === "Lab" ? 0.06 : 0) +
        0.08 * Math.sin(i / 12)
        ? "Attended"
        : "Skipped";
  });
  d.topics = [
    "Algorithms",
    "Matrix theory",
    "Network protocols",
    "Logic design",
  ].map((name) => ({ id: next(), name }));
  for (let i = 0; i < 55; i++)
    if (i % 8 !== 5)
      d.logs.push({
        id: next(),
        date: add(today, -i),
        topic: d.topics[i % 4].id,
        source: i % 3 ? "Timer" : "Manual",
        seconds: (((i * 43) % 105) + 55) * 60,
      });
  return validate(d, today);
}
