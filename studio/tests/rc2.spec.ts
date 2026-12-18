import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import type { Mode, Snapshot } from "../src/store";
import { blank } from "../src/domain";

const button = (p: Page, name: string) =>
  p.getByRole("button", { name, exact: true });
const ready = async (p: Page) =>
  expect(p.getByRole("heading", { name: "Data & recovery" })).toBeVisible();
async function switchMode(p: Page, target: Mode) {
  await button(p, "Switch workspace").click();
  await button(p, "Open " + target.toLowerCase()).click();
  await expect(p.getByRole("dialog")).toHaveCount(0);
  await expect(
    p.getByRole("heading", { name: target + " workspace" }),
  ).toBeVisible();
}
async function root(p: Page, seed?: Snapshot): Promise<Snapshot> {
  return p.evaluate(
    (seed) =>
      new Promise<Snapshot>((resolve, reject) => {
        const request = indexedDB.open("pulsecli-studio");
        request.onerror = () => reject(request.error);
        request.onsuccess = () => {
          const db = request.result;
          const tx = db.transaction(
            "workspace",
            seed ? "readwrite" : "readonly",
          );
          const store = tx.objectStore("workspace");
          if (seed) store.put(seed, "root");
          const read = store.get("root");
          tx.oncomplete = () => {
            db.close();
            resolve(read.result);
          };
          tx.onabort = () => reject(tx.error);
        };
      }),
    seed,
  );
}
async function pick(p: Page, mode: Mode, marker: string, data = blank()) {
  data.terms[0].name = marker;
  await p.locator("input[type=file]").setInputFiles({
    name: marker + ".json",
    mimeType: "application/json",
    buffer: Buffer.from(
      JSON.stringify({ format: "pulsecli-studio", version: 1, mode, data }),
    ),
  });
}
// Block exactly the next File.text call, without relying on file size or a sleep.
async function hold(p: Page) {
  await p.evaluate(() => {
    const original = File.prototype.text;
    File.prototype.text = async function () {
      File.prototype.text = original;
      const gate = new Promise<void>((resolve) =>
        window.addEventListener("release-file", () => resolve(), {
          once: true,
        }),
      );
      document.body.dataset.waiting = "true";
      await gate;
      return original.call(this).finally(() => {
        document.body.dataset.waiting = "done";
      });
    };
  });
}
async function release(p: Page) {
  await expect(p.locator("body")).toHaveAttribute("data-waiting", "true");
  await p.evaluate(() => window.dispatchEvent(new Event("release-file")));
  await expect(p.locator("body")).toHaveAttribute("data-waiting", "done");
  await p.evaluate(
    () =>
      new Promise<void>((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
      ),
  );
}
test.beforeEach(async ({ page }) => {
  await page.goto("/#data");
  await ready(page);
});
for (const source of ["Demo", "Local"] as const) {
  const target = source === "Demo" ? "Local" : "Demo";
  test(
    "PS-001 baseline probe " + source + " to " + target,
    async ({ page: p }) => {
      if (source === "Local") await switchMode(p, "Local");
      await hold(p);
      await pick(p, source, "Delayed " + source);
      await switchMode(p, target);
      const before = await root(p);
      await release(p);
      if (await button(p, "Replace workspace").isVisible()) {
        await button(p, "Replace workspace").click();
        await expect(p.getByRole("dialog")).toHaveCount(0);
        const after = await root(p);
        console.log(
          "Late confirmation wrote",
          after[target].terms[0].name,
          "into",
          target,
          "rev",
          before.rev,
          "to",
          after.rev,
        );
        throw Error("Stale confirmation reached the wrong workspace");
      }
      await expect(p.getByRole("dialog")).toHaveCount(0);
      expect(await root(p)).toEqual(before);
      await p.reload();
      await ready(p);
      expect(await root(p)).toEqual(before);
    },
  );
}
test("PS-001 superseded read cannot replace newer selection", async ({
  page: p,
}) => {
  const initial = await root(p);
  await hold(p);
  await pick(p, "Demo", "First");
  await pick(p, "Demo", "Second");
  await expect(button(p, "Replace workspace")).toBeVisible();
  await release(p);
  await button(p, "Replace workspace").click();
  await expect(p.getByRole("dialog")).toHaveCount(0);
  const after = await root(p);
  expect(after.Demo.terms[0].name).toBe("Second");
  expect(after.Local).toEqual(initial.Local);
  expect(after.rev).toBe(initial.rev + 1);
});
test("PS-001 navigation cancels a pending read even on return", async ({
  page: p,
}) => {
  const initial = await root(p);
  await hold(p);
  await pick(p, "Demo", "Stale");
  await p.goto("/#study");
  await expect(p.locator("h1")).toHaveText("Study tracker");
  await p.goto("/#data");
  await ready(p);
  await release(p);
  await expect(p.getByRole("dialog")).toHaveCount(0);
  expect(await root(p)).toEqual(initial);
});
test("PS-001 switching back cannot revive an old request", async ({
  page: p,
}) => {
  await hold(p);
  await pick(p, "Demo", "Old");
  await switchMode(p, "Local");
  await switchMode(p, "Demo");
  const before = await root(p);
  await release(p);
  await expect(p.getByRole("dialog")).toHaveCount(0);
  expect(await root(p)).toEqual(before);
});
test("PS-001 confirmation checks the current transaction revision", async ({
  page: p,
  context,
}) => {
  const other = await context.newPage();
  await other.goto("/#data");
  await ready(other);
  await pick(p, "Demo", "Outdated");
  await expect(button(p, "Replace workspace")).toBeVisible();
  await switchMode(other, "Local");
  await switchMode(other, "Demo");
  const before = await root(p);
  await button(p, "Replace workspace").click();
  await expect(p.getByRole("alert")).toContainText("changed elsewhere");
  expect(await root(p)).toEqual(before);
});
test("PS-001 storage guard rejects equal revision with wrong mode", async ({
  page: p,
}) => {
  await pick(p, "Demo", "Wrong target");
  await expect(button(p, "Replace workspace")).toBeVisible();
  const before = await root(p, { ...(await root(p)), mode: "Local" });
  await button(p, "Replace workspace").click();
  await expect(p.getByRole("alert")).toContainText("Workspace changed");
  expect(await root(p)).toEqual(before);
});
test("PS-001 valid Local restore requires consent and leaves Demo intact", async ({
  page: p,
}) => {
  await switchMode(p, "Local");
  const initial = await root(p);
  await pick(p, "Demo", "Cross mode");
  await expect(p.getByRole("alert")).toContainText("rejected");
  await pick(p, "Local", "Personal sample");
  await expect(p.getByRole("dialog")).toContainText("Local semesters");
  await p.keyboard.press("Escape");
  expect(await root(p)).toEqual(initial);
  await pick(p, "Local", "Personal sample");
  await button(p, "Replace workspace").click();
  await expect(p.getByRole("dialog")).toHaveCount(0);
  await p.reload();
  await ready(p);
  const after = await root(p);
  expect(after.Local.terms[0].name).toBe("Personal sample");
  expect(after.Demo).toEqual(initial.Demo);
});
const year = 365 * 86400000;
test("PS-002 carry a suspect timer through unrelated saves and recovery backup", async ({
  page: p,
}) => {
  const initial = await root(p);
  initial.Demo.timer = {
    topic: initial.Demo.topics[0].id,
    elapsed: 45000,
    since: Date.now() - year,
  };
  await root(p, initial);
  await p.reload();
  await ready(p);
  await button(p, "Edit semester").click();
  await p.getByLabel("Name", { exact: true }).fill("Syllabus");
  await button(p, "Save").click();
  await expect(p.getByRole("dialog")).toHaveCount(0);
  const saved = await root(p);
  expect(saved.Demo.timer).toEqual(initial.Demo.timer);
  expect(saved.Demo.logs).toEqual(initial.Demo.logs);
  expect(saved.Demo.terms[0].name).toBe("Syllabus");
  await switchMode(p, "Local");
  await pick(p, "Local", "Replaced local");
  await button(p, "Replace workspace").click();
  await expect(p.getByRole("dialog")).toHaveCount(0);
  await switchMode(p, "Demo");
  expect((await root(p)).Demo).toEqual(saved.Demo);
  const file = p.waitForEvent("download");
  p.once("dialog", (d) => d.accept());
  await button(p, "Create backup").click();
  const buffer = readFileSync(await (await file).path());
  const copy = JSON.parse(buffer.toString());
  expect(copy.data).toEqual(
    JSON.parse(JSON.stringify({ ...saved.Demo, timer: null })),
  );
  expect((await root(p)).Demo).toEqual(saved.Demo);
  await p
    .locator("input[type=file]")
    .setInputFiles({ name: "copy.json", mimeType: "application/json", buffer });
  await expect(button(p, "Replace workspace")).toBeVisible();
  await p.keyboard.press("Escape");
  expect((await root(p)).Demo).toEqual(saved.Demo);
});
test("PS-002 live expiration blocks finish and pause without inventing study", async ({
  page: p,
}) => {
  const initial = await root(p);
  const now = Date.now();
  await p.clock.setFixedTime(now);
  initial.Demo.timer = {
    topic: initial.Demo.topics[0].id,
    elapsed: 5000,
    since: now - year + 60000,
  };
  await root(p, initial);
  await p.reload();
  await ready(p);
  await p.goto("/#study");
  await expect(button(p, "Finish")).toBeEnabled();
  await p.clock.setFixedTime(now + 61000);
  await expect(button(p, "Finish")).toBeDisabled();
  await expect(button(p, "Pause")).toBeDisabled();
  await expect(p.getByRole("alert")).toContainText("365");
  expect(await root(p)).toEqual(initial);
});
test("PS-002 clock correction recovers the original session", async ({
  page: p,
}) => {
  const initial = await root(p);
  const now = Date.now();
  await p.clock.setFixedTime(now);
  initial.Demo.timer = {
    topic: initial.Demo.topics[0].id,
    elapsed: 8000,
    since: now + 1000,
  };
  await root(p, initial);
  await p.reload();
  await ready(p);
  await p.getByRole("link", { name: "Review timer" }).click();
  await expect(button(p, "Finish")).toBeDisabled();
  await p.clock.setFixedTime(now + 4000);
  await expect(button(p, "Finish")).toBeEnabled();
  await button(p, "Finish").click();
  await expect(button(p, "Start")).toBeVisible();
  const after = await root(p);
  expect(after.Demo.logs).toHaveLength(initial.Demo.logs.length + 1);
  expect(after.Demo.logs.at(-1)?.seconds).toBe(11);
  expect(after.Demo.timer).toBeNull();
});
test("PS-002 stale timer at restore confirmation gets revalidated", async ({
  page: p,
}) => {
  const initial = await root(p);
  const now = Date.now();
  await p.clock.setFixedTime(now);
  const d = blank();
  d.topics = [{ id: "topic", name: "Topic" }];
  d.timer = { topic: "topic", elapsed: 5000, since: now - year + 60000 };
  await pick(p, "Demo", "Expires during confirmation", d);
  await expect(button(p, "Replace workspace")).toBeVisible();
  await p.clock.setFixedTime(now + 61000);
  await button(p, "Replace workspace").click();
  await expect(p.getByRole("alert")).toContainText("365");
  expect(await root(p)).toEqual(initial);
});
for (const problem of ["expired", "future"] as const) {
  for (const slot of ["Demo", "Local"] as const) {
    test(
      "PS-002 baseline probe " + problem + " " + slot,
      async ({ page: p }) => {
        const initial = await root(p);
        const now = await p.evaluate(() => Date.now());
        initial.Local.topics = [{ name: "Robotics", id: "robotics" }];
        initial.Local.logs = [
          {
            id: "lesson",
            seconds: 600,
            topic: "robotics",
            date: initial.Local.terms[0].from,
            source: "Manual",
          },
        ];
        initial[slot].timer = {
          topic: initial[slot].topics[0].id,
          elapsed: 5000,
          since: problem === "expired" ? now - year - 50000 : now + 3600000,
        };
        const seeded = await root(p, initial);
        await p.reload();
        const failure = p
          .locator("section[role=alert]")
          .filter({ hasText: "Storage unavailable" });
        await p.locator("h1").or(failure).first().waitFor();
        if (await failure.isVisible()) throw Error(await failure.innerText());
        await ready(p);
        expect(await root(p)).toEqual(seeded);
        if (slot === "Local") await switchMode(p, slot);
        await p.goto("/#study");
        await expect(p.getByRole("alert")).toContainText(
          problem === "expired" ? "365" : "clock",
        );
        await expect(button(p, "Finish")).toBeDisabled();
        await expect(button(p, "Pause")).toBeDisabled();
        if (slot === "Local" && problem === "future")
          await p.screenshot({ path: "evidence/screens/clock-recovery.png" });
        p.once("dialog", (d) => d.dismiss());
        await button(p, "Discard").click();
        expect((await root(p))[slot]).toEqual(seeded[slot]);
        p.once("dialog", (d) => d.accept());
        await button(p, "Discard").click();
        await expect(button(p, "Start")).toBeVisible();
        await p.reload();
        await expect(button(p, "Start")).toBeVisible();
        const after = await root(p);
        expect(after[slot]).toEqual({ ...seeded[slot], timer: null });
        const other = slot === "Local" ? "Demo" : "Local";
        expect(after[other]).toEqual(seeded[other]);
      },
    );
  }
}
