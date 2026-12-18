// Same-origin RC1 to RC2 test using real service workers and an isolated browser context.
import { chromium } from "playwright";
import { createServer } from "node:http";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import assert from "node:assert/strict";
function site(folder) {
  return new Map(
    [
      "index.html",
      "pulse.svg",
      "sw.js",
      ...readdirSync(join(folder, "assets")).map((f) => "assets/" + f),
    ].map((f) => ["/" + f, readFileSync(join(folder, f))]),
  );
}
let files = site(process.argv[2] || "../rc1/dist");
const candidate = site(process.argv[3] || "dist");
const server = createServer((req, res) => {
  const name = req.url === "/" ? "/index.html" : req.url;
  if (!files.has(name)) {
    res.writeHead(404);
    res.end();
    return;
  }
  const type = {
    js: "application/javascript",
    css: "text/css",
    woff2: "font/woff2",
    html: "text/html",
    svg: "image/svg+xml",
  }[name.split(".").pop()];
  res.writeHead(200, { "Content-Type": type, "Cache-Control": "no-store" });
  res.end(files.get(name));
});
const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH,
  args: ["--no-proxy-server"],
});
const context = await browser.newContext();
context.setDefaultTimeout(15000);
const base = Date.now(),
  year = 365 * 86400000;
async function snapshot(page) {
  return page.evaluate(
    () =>
      new Promise((resolve, reject) => {
        const open = indexedDB.open("pulsecli-studio");
        open.onerror = () => reject(open.error);
        open.onsuccess = () => {
          const db = open.result;
          const r = db
            .transaction("workspace")
            .objectStore("workspace")
            .get("root");
          r.onsuccess = () => {
            db.close();
            resolve(r.result);
          };
          r.onerror = () => reject(r.error);
        };
      }),
  );
}
try {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const url = "http://127.0.0.1:" + server.address().port + "/";
  const old = await context.newPage();
  await old.clock.setFixedTime(base);
  await old.goto(url + "#study");
  await old.getByText(/PulseCLI Studio · 1.0 RC1/).waitFor();
  await old.waitForFunction(() => !!navigator.serviceWorker.controller);
  await old.getByRole("button", { name: "Start", exact: true }).click();
  await old.getByRole("button", { name: "Pause", exact: true }).waitFor();
  await old.getByRole("button", { name: "Demo mode" }).click();
  await old.getByRole("button", { name: "Open local", exact: true }).click();
  await old.getByRole("button", { name: "Local workspace" }).waitFor();
  const before = await snapshot(old);
  assert.equal(before.mode, "Local");
  assert.equal(before.Demo.timer.since, base);
  console.log(
    "RC1 controlled. Demo timer running, Local selected, revision",
    before.rev,
  );
  files = candidate;
  await old.evaluate(async () => {
    const reg = await navigator.serviceWorker.ready;
    await reg.update();
  });
  await old.waitForFunction(
    async () => !!(await navigator.serviceWorker.ready).waiting,
  );
  await old.close();
  const current = await context.newPage();
  await current.clock.setFixedTime(base + year + 1000);
  await current.goto(url + "#data");
  await current.getByText(/PulseCLI Studio · 1.0 RC2/).waitFor();
  await current.getByRole("button", { name: "Local workspace" }).waitFor();
  assert.deepEqual(await snapshot(current), before);
  console.log(
    "RC2 controlled after update. Entire RC1 snapshot identical at 365 days plus one second.",
  );
  await context.setOffline(true);
  await current.reload();
  await current.getByText(/PulseCLI Studio · 1.0 RC2/).waitFor();
  await current.getByRole("button", { name: "Local workspace" }).click();
  await current.getByRole("button", { name: "Open demo", exact: true }).click();
  await current.getByRole("link", { name: "Review timer" }).click();
  await current.getByRole("alert").filter({ hasText: "365 days" }).waitFor();
  current.once("dialog", (d) => d.accept());
  await current.getByRole("button", { name: "Discard" }).click();
  await current.getByRole("button", { name: "Start", exact: true }).waitFor();
  await current.reload();
  await current.getByRole("button", { name: "Start", exact: true }).waitFor();
  assert.deepEqual(await snapshot(current), {
    ...before,
    mode: "Demo",
    rev: before.rev + 2,
    Demo: { ...before.Demo, timer: null },
  });
  console.log(
    "PASS offline reload, mode switch, confirmed discard and second reload. Only mode, revision and unfinished timer changed.",
  );
} finally {
  await browser.close();
  server.close();
}
