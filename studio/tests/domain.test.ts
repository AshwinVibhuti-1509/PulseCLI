import { test, expect } from "vitest";
import fixtures from "./parity.json";
import * as math from "../src/math";
import {
  day,
  add,
  demo,
  summary,
  validate,
  holiday,
  period,
  range,
  elapsed,
  blank,
} from "../src/domain";
import { cell, restore, backup } from "../src/store";
for (const [i, row] of fixtures.cases.entries()) {
  test("Python " + row.fn + " " + i, () => {
    const run = () =>
      Reflect.apply(math[row.fn as keyof typeof math], null, row.args);
    if (row.invalid) expect(run).toThrow();
    else expect(run()).toStrictEqual(row.result);
  });
}
test("ISO year boundary", () =>
  expect(period("2021-01-01", "Weekly")).toBe("2020-W53"));
test("Leap day", () =>
  expect(range("2024-02-28", "2024-03-01")[1]).toBe("2024-02-29"));
test("Clock suspension", () =>
  expect(elapsed({ since: 100, elapsed: 23, topic: "t" }, 1100)).toBe(1023));
test("Deterministic seed", () => expect(demo()).toEqual(demo()));
test("Versioned round trip", () => {
  const d = demo();
  d.terms[0].name = "試験";
  expect(restore(backup(d, "Demo"), "Demo")).toEqual(d);
});
test("Mode boundary", () =>
  expect(() => restore(backup(blank(), "Demo"), "Local")).toThrow());
test("Unknown version", () =>
  expect(() => restore('{"version":2}', "Demo")).toThrow());
test.each(["=1", "  +1", "\t@x", "-1", "＝cmd", "\rformula"])("CSV %s", (s) =>
  expect(cell(s).startsWith("\"'")).toBe(true),
);
test("Duplicate physical identity", () => {
  const d = demo(),
    rows = d.terms[0].meetings;
  rows.push({ ...rows[0], room: "Elsewhere", id: "other" });
  expect(() => validate(d)).toThrow(/Duplicate/);
});
test("Broken generation", () => {
  const d = demo();
  d.terms[0].meetings.pop();
  expect(() => validate(d)).toThrow(/incomplete/);
});
test("Prevent future records", () => {
  const d = demo();
  d.terms[0].meetings.at(-1)!.outcome = "Skipped";
  expect(() => validate(d)).toThrow();
});
test("Semester cannot orphan records", () => {
  const d = demo();
  d.terms[0].from = day();
  expect(() => validate(d)).toThrow();
});
test("No inference", () => {
  const s = summary(demo().terms[0].meetings.filter((m) => m.date === day()));
  expect([s.n, s.t, s.review.length]).toEqual([0, 0, 4]);
});
test("Holiday excludes active opportunities only", () => {
  const d = demo(),
    t = d.terms[0],
    s = add(day(), 1),
    n = summary(t.meetings).n;
  t.meetings.find((m) => m.date === s)!.cancel = "Cancelled";
  holiday(t, s);
  expect(summary(t.meetings).n).toBe(n - 4);
  holiday(t, s);
  expect(summary(t.meetings).n).toBe(n - 1);
  validate(d);
});
test("Missing topic", () => {
  const d = demo();
  d.topics = [];
  expect(() => validate(d)).toThrow();
});
test("Reject noncanonical day", () => {
  const d = blank();
  d.terms[0].from = "2025-02-29";
  expect(() => validate(d)).toThrow();
});
