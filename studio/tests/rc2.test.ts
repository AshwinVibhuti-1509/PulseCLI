import { test, expect } from "vitest";
import { blank, checkedElapsed, timerProblem, validate } from "../src/domain";
import {
  backup,
  restore,
  assertRestoreTarget,
  type RestoreRequest,
} from "../src/store";
const limit = 365 * 86400000;
const now = 2 * limit;
const timer = { topic: "test", elapsed: 80, since: limit + 80 };
const request: RestoreRequest = {
  type: "Restore",
  mode: "Local",
  rev: 5,
  data: blank(),
};
test("PS-001 exact target", () =>
  expect(() =>
    assertRestoreTarget(request, { mode: "Local", rev: 5 }),
  ).not.toThrow());
test("PS-001 wrong mode even at the same revision", () =>
  expect(() => assertRestoreTarget(request, { mode: "Demo", rev: 5 })).toThrow(
    /changed/,
  ));
test("PS-001 changed away and back", () =>
  expect(() => assertRestoreTarget(request, { mode: "Local", rev: 7 })).toThrow(
    /changed/,
  ));
test("PS-002 inclusive 365 days including paused time", () =>
  expect(checkedElapsed(timer, now)).toBe(limit));
test("PS-002 one millisecond overdue", () =>
  expect(() => checkedElapsed(timer, now + 1)).toThrow(/365/));
test("PS-002 clock rollback blocks timing", () =>
  expect(() => checkedElapsed(timer, timer.since - 1)).toThrow(/clock/));
test("PS-002 paused timer is independent of wall clock", () =>
  expect(checkedElapsed({ ...timer, since: null }, now + limit)).toBe(80));
test("PS-002 empty timer", () => expect(timerProblem(null)).toBeNull());
test("PS-002 epoch timestamp is a running timer", () =>
  expect(timerProblem({ ...timer, since: 0 }, now)).toMatch(/365/));
function expired() {
  const d = blank();
  d.topics = [{ id: timer.topic, name: "Sample" }];
  d.timer = { ...timer };
  return d;
}
test("PS-002 persisted timer survives unrelated edit", () => {
  const d = expired();
  const copy = structuredClone(d);
  copy.terms[0].name = "New name";
  expect(validate(copy, undefined, d.timer)).toEqual(copy);
  expect(d.timer).toEqual(timer);
});
test("PS-002 cannot inject an expired timer", () => {
  const d = expired();
  expect(() => validate(d)).toThrow(/365/);
  expect(() => validate(d, undefined, { ...timer, elapsed: 10 })).toThrow(
    /365/,
  );
});
test("PS-002 invalid stored timer reference remains invalid", () => {
  const d = expired();
  d.topics = [];
  expect(() => validate(d, undefined, d.timer)).toThrow(/topic/);
});
test("PS-002 invalid stored timer shape remains invalid", () => {
  const d = expired();
  d.timer!.elapsed = -1;
  expect(() => validate(d, undefined, d.timer)).toThrow(/elapsed/);
});
test("PS-002 invalid academic records remain invalid", () => {
  const d = expired();
  d.selected = "missing";
  expect(() => validate(d, undefined, d.timer)).toThrow(/semester/);
});
test("PS-002 expired external backup still fails strict import", () => {
  expect(() => restore(backup(expired(), "Demo"), "Demo")).toThrow(/365/);
});
test("PS-002 future timer in external backup still fails strict import", () => {
  const d = expired();
  d.timer!.since = Date.now() + 3600000;
  expect(() => restore(backup(d, "Local"), "Local")).toThrow(/clock/);
});
