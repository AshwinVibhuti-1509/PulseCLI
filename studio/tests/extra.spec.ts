import { test, expect } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { day, add } from "../src/domain";
test("failed write is visible and does not change the active mode", async ({
  page,
}) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Demo mode" }).click();
  await page.evaluate(() => {
    IDBObjectStore.prototype.put = () => {
      throw new DOMException("Test quota exhausted", "QuotaExceededError");
    };
  });
  await page.getByText("Open local", { exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("Save failed");
  await page.reload();
  await expect(page.getByRole("button", { name: "Demo mode" })).toBeVisible();
});
test("edit semester and subject, reject orphaning, single session and stable reschedule identity", async ({
  page: p,
}) => {
  await p.goto("/#attendance");
  const btn = (name: string) => p.getByRole("button", { name, exact: true });
  const save = async () => {
    await btn("Save").click();
    await expect(p.locator("dialog")).toHaveCount(0);
  };
  await btn("Edit semester").click();
  await p.getByLabel("Starts").fill(day());
  await btn("Save").click();
  await expect(p.getByRole("alert")).toContainText("original semester");
  await p.keyboard.press("Escape");
  await btn("Edit semester").click();
  await p.getByLabel("Name", { exact: true }).fill("Sample term");
  await save();
  await btn("Subjects").click();
  await p.locator(".session").first().click();
  await p.getByLabel("Name", { exact: true }).fill("Fictional subject");
  await save();
  await p.goto("/#timetable");
  await btn("Add session").click();
  await p.getByLabel("Start", { exact: true }).fill("07:00");
  await p.getByLabel("End", { exact: true }).fill("07:45");
  await p.getByLabel("Room (optional)").fill("Original room");
  await save();
  const getId = () =>
    p.evaluate(
      () =>
        new Promise<string>((resolve, reject) => {
          const q = indexedDB.open("pulsecli-studio");
          q.onsuccess = () => {
            const r = q.result
              .transaction("workspace")
              .objectStore("workspace")
              .get("root");
            r.onsuccess = () => {
              const row = r.result.Demo.terms[0].meetings.find(
                (m: { start: string }) => m.start === "07:00",
              );
              q.result.close();
              if (row) resolve(row.id);
              else reject(Error("session not found"));
            };
          };
        }),
    );
  const before = await getId();
  await p.locator(".slot").filter({ hasText: "Original room" }).click();
  await p.locator("dialog input[name=date]").fill(add(day(), 1));
  await save();
  await expect.poll(getId).toBe(before);
  await btn("Day").click();
  await btn("Next").click();
  await expect(
    p.locator(".slot").filter({ hasText: "Original room" }),
  ).toContainText("Fictional subject");
});
test("additional workspace accessibility scans", async ({ page }) => {
  for (const route of [
    "attendance",
    "timetable",
    "forecast",
    "study",
    "analytics",
    "terminal",
    "data",
    "engineering",
  ]) {
    await page.goto("/#" + route);
    await page.locator("h1").waitFor();
    await page.waitForTimeout(200);
    const result = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    console.log(
      route,
      "incomplete",
      result.incomplete.map((v) => [v.id, v.nodes[0].target]),
      "violations",
      result.violations.map((v) => [v.id, v.nodes[0].target]),
    );
    expect.soft(result.violations.map((v) => v.id)).toEqual([]);
  }
});
