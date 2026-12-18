import { test, expect, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { readFileSync } from "node:fs";
import { day, add } from "../src/domain";
const button = (page: Page, name: string) =>
  page.getByRole("button", { name, exact: true });
const go = async (page: Page, name: string) => {
  await page
    .getByRole("navigation")
    .getByRole("link", { name, exact: true })
    .click();
  await expect(page.locator("h1")).toHaveText(name);
};
const field = (page: Page, name: string) =>
  ["Subject", "Category", "Outcome"].includes(name)
    ? page.getByRole("dialog").getByRole("combobox", { name, exact: true })
    : page.getByRole("dialog").getByLabel(name, { exact: true });
async function save(p: Page, name = "Save") {
  await button(p, name).click();
  await expect(p.getByRole("dialog")).toHaveCount(0);
}
async function local(p: Page) {
  await button(p, "Demo mode").click();
  await save(p, "Open local");
  await expect(button(p, "Local workspace")).toBeVisible();
}
async function subject(p: Page) {
  await go(p, "Attendance");
  await button(p, "Add subject").click();
  await field(p, "Name").fill("=Fiction Ω");
  await field(p, "Subject code").fill("FI101");
  await save(p);
}
async function download(p: Page, name: string) {
  const pending = p.waitForEvent("download");
  await button(p, name).click();
  return readFileSync(await (await pending).path(), "utf8");
}
test.beforeEach(async ({ page }, info) => {
  if (info.title.includes("blocked database")) return;
  await page.goto("/");
  await expect(page.locator("h1")).toHaveText("Command centre");
});
for (const [width, height] of [
  [1366, 768],
  [1440, 900],
  [1920, 1080],
  [390, 844],
  [320, 680],
  [768, 1024],
  [1024, 768],
]) {
  test("viewport " + width, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (err) => errors.push(err.message));
    await page.setViewportSize({ width, height });
    await page.evaluate(() => document.fonts.ready);
    const routes = [
      "home",
      "forecast",
      "analytics",
      "attendance",
      "timetable",
      "study",
      "terminal",
      "data",
      "engineering",
    ];
    for (const route of routes) {
      if (route !== "home") await page.goto("/#" + route);
      await page.waitForTimeout(180);
      const stats = await page.evaluate(() => {
        const el = document.querySelector("main")!;
        return [
          document.documentElement.scrollWidth - innerWidth,
          el.scrollWidth - el.clientWidth,
          el.scrollHeight - el.clientHeight,
        ];
      });
      if (route === "home" || width === 1440 || width === 390)
        await page.screenshot({
          path: "evidence/screens/" + route + "-" + width + ".png",
          fullPage: width < 900,
        });
      console.log(width, route, stats.join("/"));
      expect.soft(stats[0]).toBeLessThanOrEqual(1);
      expect.soft(stats[1]).toBeLessThanOrEqual(1);
      if (route === "home" && width >= 1366)
        expect.soft(stats[2]).toBeLessThanOrEqual(1);
    }
    expect(errors).toEqual([]);
  });
}
test("demo navigation and keyboard", async ({ page: p }) => {
  await expect(p.getByText("Overall attendance")).toBeVisible();
  const toggle = button(p, "Toggle navigation");
  await toggle.focus();
  await p.keyboard.press("Enter");
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await toggle.press("Space");
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await button(p, "Add semester").press("Enter");
  await p.keyboard.press("Escape");
  await expect(p.locator("dialog")).toHaveCount(0);
  await p.setViewportSize({ width: 390, height: 844 });
  await toggle.click();
  await go(p, "Timetable");
});
test("local records, semester isolation, correction, duplicate and confirmed deletion", async ({
  page: p,
}) => {
  await local(p);
  await button(p, "Add semester").click();
  await field(p, "Name").fill("Winter sample");
  await save(p);
  await subject(p);
  await button(p, "Log attendance").click();
  await field(p, "Outcome").selectOption("Skipped");
  await save(p);
  await expect(p.locator("main")).toContainText("0 / 1 trusted");
  await button(p, "Log attendance").click();
  await field(p, "Outcome").selectOption("Attended");
  await button(p, "Save").click();
  await expect(p.getByRole("alert")).toContainText("Duplicate");
  await p.keyboard.press("Escape");
  await p.locator(".session").first().click();
  await field(p, "Outcome").selectOption("Attended");
  await save(p);
  await p.reload();
  await expect(p.locator("main")).toContainText("1 / 1 trusted");
  await p.getByLabel("Selected semester").selectOption({ label: "Semester 1" });
  await expect(p.locator("main")).toContainText("0 / 0 trusted");
  await p
    .getByLabel("Selected semester")
    .selectOption({ label: "Winter sample" });
  await p.locator(".session").first().click();
  p.once("dialog", (d) => d.dismiss());
  await button(p, "Delete").click();
  await expect(p.locator("dialog")).toBeVisible();
  p.once("dialog", (d) => d.accept());
  await button(p, "Delete").click();
  await expect(p.locator("main")).toContainText("0 / 0 trusted");
});
test("timetable generation, holiday, cancellation, stable ids, linked attendance", async ({
  page: p,
}) => {
  await local(p);
  await subject(p);
  await go(p, "Timetable");
  await button(p, "Add session").click();
  await field(p, "Category").selectOption("Lab");
  await field(p, "Repeat weekly").check();
  await field(p, "Generate through").fill(add(day(), 14));
  await save(p, "Generate sessions");
  await expect(p.locator("main")).toContainText("3 active sessions");
  await expect(p.locator(".slot").first()).toContainText("Pending");
  await p.locator(".slot").first().click();
  await p.locator("dialog").getByText("Log attendance").click();
  await field(p, "Outcome").selectOption("Attended");
  await save(p);
  await button(p, "Holiday").click();
  await field(p, "Holiday date").fill(add(day(), 7));
  await save(p, "Toggle holiday");
  await expect(p.locator("main")).toContainText("2 active sessions");
  await button(p, "Next").click();
  await expect(p.locator(".slot").first()).toContainText("Holiday");
  await button(p, "Next").click();
  await p.locator(".slot").first().click();
  await field(p, "Room (optional)").fill("Lab Z");
  await field(p, "Start").fill("09:15");
  await save(p);
  await p.locator(".slot").first().click();
  p.once("dialog", (d) => d.accept());
  await button(p, "Cancel session").click();
  await expect(p.locator("main")).toContainText("1 active sessions");
  await go(p, "Forecast lab");
  await expect(p.locator(".metric").nth(1).locator("b")).toHaveText("0");
  await expect(p.locator(".metric").first()).toContainText("1 of 1 attended");
});
test("scenario and analytics controls", async ({ page: p }) => {
  await go(p, "Forecast lab");
  await p.getByRole("spinbutton", { name: "Planning target (%)" }).fill("99");
  await expect(p.locator("main")).toContainText("Target unreachable");
  await p.getByRole("spinbutton", { name: "Future attended" }).fill("2");
  await p.getByRole("spinbutton", { name: "Future skipped" }).fill("1");
  await expect(p.locator("main")).toContainText("Partial scenario");
  await go(p, "Analytics");
  await button(p, "Monthly").click();
  await expect(p.locator("main")).toContainText("Monthly attendance");
  await button(p, "Daily").click();
  await p.locator(".heat button").first().focus();
  await expect(p.locator("[aria-live=polite]").first()).toContainText("·");
});
test("timer across reload, manual entry and correction", async ({
  page: p,
}) => {
  await local(p);
  await go(p, "Study tracker");
  await button(p, "Add topic").click();
  await field(p, "Name").fill("Robotics");
  await save(p);
  await button(p, "Start").click();
  await p.waitForTimeout(1300);
  await p.reload();
  await button(p, "Pause").click();
  await expect(button(p, "Resume")).toBeVisible();
  await button(p, "Resume").click();
  await button(p, "Finish").click();
  await expect(p.locator(".session")).toContainText("Timer");
  await button(p, "Log study").click();
  await field(p, "Estimated minutes").fill("51");
  await save(p);
  await p.locator(".session").filter({ hasText: "Manual" }).click();
  await field(p, "Estimated minutes").fill("55");
  await save(p);
  await expect(p.locator("main")).toContainText("55m");
});
test("downloads, reset, validated restore and malformed import", async ({
  page: p,
}) => {
  await go(p, "Attendance");
  await button(p, "Add subject").click();
  await field(p, "Name").fill("=Fiction Ω");
  await field(p, "Subject code").fill("FI101");
  await save(p);
  await button(p, "Log attendance").click();
  await field(p, "Subject").selectOption({ label: "=Fiction Ω" });
  await field(p, "Outcome").selectOption("Attended");
  await save(p);
  await go(p, "Data & recovery");
  expect(await download(p, "Export CSV")).toContain("'=Fiction Ω");
  const json = await download(p, "Export JSON"),
    backup = await download(p, "Create backup");
  expect(JSON.parse(backup).data).toEqual(JSON.parse(json));
  p.once("dialog", (d) => d.accept());
  await button(p, "Reset demo data").click();
  await expect(p.locator("main")).toContainText("448 sessions");
  for (const text of [
    "{",
    backup.replace('"version": 1', '"version": 8'),
    backup.replace('"sub": "s0"', '"sub": "orphan"'),
  ]) {
    await p
      .locator("[type=file]")
      .setInputFiles({
        name: "bad.json",
        mimeType: "application/json",
        buffer: Buffer.from(text),
      });
    await expect(p.getByRole("alert")).toContainText("rejected");
  }
  await p
    .locator("[type=file]")
    .setInputFiles({
      name: "good.json",
      mimeType: "application/json",
      buffer: Buffer.from(backup),
    });
  await save(p, "Replace workspace");
  await p.reload();
  expect(JSON.parse(await download(p, "Export JSON"))).toEqual(
    JSON.parse(json),
  );
});
test("read-only simulator and history", async ({ page: p }) => {
  await go(p, "Terminal");
  const input = p.getByRole("textbox", { name: "Command" });
  await input.fill(
    'pulse forecast scenario "Linear Algebra" --attend 2 --skip 1',
  );
  await input.press("Enter");
  await expect(p.locator("pre")).toContainText("85% target");
  await input.press("ArrowUp");
  await expect(input).toHaveValue(/scenario/);
  await input.press("ArrowDown");
  await input.fill("<script>alert(1)</script>");
  await input.press("Enter");
  await expect(p.locator("pre")).toContainText("Unsupported");
});
test("blocked database gives a visible error", async ({ page: p }) => {
  await p.addInitScript(() => {
    Object.defineProperty(window, "indexedDB", { value: undefined });
  });
  await p.goto("/");
  await expect(p.getByRole("alert")).toContainText("Storage unavailable");
});
test("stale tab cannot overwrite", async ({ page: p, context }) => {
  const other = await context.newPage();
  await other.goto("/");
  await expect(other.locator("h1")).toBeVisible();
  await local(p);
  await button(other, "Demo mode").click();
  await button(other, "Open local").click();
  await expect(other.getByRole("alert")).toContainText("changed elsewhere");
});
test("offline reload and hash routing", async ({ page: p, context }) => {
  await p.evaluate(() => navigator.serviceWorker.ready.then(() => true));
  await p.waitForFunction(() => !!navigator.serviceWorker.controller);
  await go(p, "Analytics");
  await context.setOffline(true);
  await p.reload();
  await expect(p.locator("h1")).toHaveText("Analytics");
});
test("dashboard accessibility scan", async ({ page }) => {
  const result = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  console.log('home incomplete', result.incomplete.map((v) => [v.id, v.nodes[0].target]));
  console.log(result.violations.map((v) => [v.id, v.nodes[0].target]));
  expect(result.violations.map((v) => v.id)).toEqual([]);
});
