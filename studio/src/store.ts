import { demo, blank, validate, type Data } from "./domain";
export type Mode = "Demo" | "Local";
export type Snapshot = { rev: number; mode: Mode; Demo: Data; Local: Data };
export type RestoreRequest = {
  type: "Restore";
  mode: Mode;
  rev: number;
  data: Data;
};
export function assertRestoreTarget(
  request: RestoreRequest,
  current: Pick<Snapshot, "mode" | "rev">,
) {
  if (request.mode !== current.mode || request.rev !== current.rev)
    throw Error("Workspace changed. Reload and select the backup again.");
}
function open() {
  return new Promise<IDBDatabase>((resolve, reject) => {
    const req = indexedDB.open("pulsecli-studio", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("workspace");
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
    req.onblocked = () => reject(Error("Close other Studio tabs and reload."));
  });
}
// Validate both slots inside the transaction. A stale tab cannot overwrite another commit.
export async function transact(next?: Snapshot | RestoreRequest) {
  const db = await open();
  return new Promise<Snapshot>((resolve, reject) => {
    const tx = db.transaction("workspace", "readwrite"),
      store = tx.objectStore("workspace"),
      read = store.get("root");
    let result: Snapshot;
    tx.oncomplete = () => {
      db.close();
      resolve(result);
    };
    tx.onabort = () => {
      db.close();
      reject(tx.error || Error("Transaction aborted."));
    };
    read.onsuccess = () => {
      try {
        const old = read.result;
        if (next && next.rev !== old?.rev)
          throw Error("Workspace changed elsewhere. Reload before editing.");
        let value: Snapshot;
        if (next && "type" in next) {
          // Use the actual transaction read for both the guard and the untouched slot.
          assertRestoreTarget(next, old);
          value = { ...old, [next.mode]: validate(next.data) };
        } else {
          value =
            next ??
            (old === undefined
              ? { rev: 0, mode: "Demo", Demo: demo(), Local: blank() }
              : old);
        }
        if (
          !["Demo", "Local"].includes(value.mode) ||
          !Number.isSafeInteger(value.rev)
        )
          throw Error("Unsupported storage format.");
        result = {
          rev: value.rev + (next ? 1 : 0),
          mode: value.mode,
          Demo: validate(value.Demo, undefined, old?.Demo?.timer),
          Local: validate(value.Local, undefined, old?.Local?.timer),
        };
        if (next || old === undefined) store.put(result, "root");
      } catch (e) {
        reject(e);
        tx.abort();
      }
    };
  });
}
export function backup(data: Data, mode: Mode) {
  return JSON.stringify(
    { format: "pulsecli-studio", version: 1, mode, data },
    null,
    2,
  );
}
export function restore(text: string, mode: Mode) {
  const b = JSON.parse(text);
  if (
    b?.format !== "pulsecli-studio" ||
    b.version !== 1 ||
    b.mode !== mode ||
    Object.keys(b).length !== 4
  )
    throw Error("Choose a Studio v1 backup matching this workspace mode.");
  return validate(b.data);
}
export function cell(value: string) {
  const safe = /^[\s\u200b\uFEFF]*[=+@\-＝＋－＠]|^[\t\r\n]/u.test(value)
    ? "'" + value
    : value;
  return '"' + safe.replaceAll('"', '""') + '"';
}
export function csv(d: Data) {
  const rows = [
    [
      "type",
      "id",
      "semester_id",
      "semester",
      "date",
      "reference_id",
      "subject_or_topic",
      "code",
      "kind",
      "start",
      "end",
      "room",
      "outcome",
      "duration_seconds",
      "source",
      "rule_id",
    ],
  ];
  for (const t of d.terms)
    for (const m of t.meetings) {
      const s = t.subjects.find((x) => x.id === m.sub)!;
      rows.push([
        "session",
        m.id,
        t.id,
        t.name,
        m.date,
        m.sub,
        s.name,
        s.code,
        m.kind,
        m.start,
        m.end,
        m.room,
        m.cancel || m.outcome || "Unrecorded",
        "",
        m.scheduled ? "Scheduled" : "Manual",
        m.rule || "",
      ]);
    }
  for (const l of d.logs)
    rows.push([
      "study",
      l.id,
      "",
      "",
      l.date,
      l.topic,
      d.topics.find((x) => x.id === l.topic)!.name,
      "",
      "",
      "",
      "",
      "",
      "",
      String(l.seconds),
      l.source,
      "",
    ]);
  return "\ufeff" + rows.map((r) => r.map(cell).join(",")).join("\r\n");
}
export function download(filename: string, body: string) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([body], {
      type: filename.endsWith("csv")
        ? "text/csv;charset=utf-8"
        : "application/json",
    }),
  );
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}
