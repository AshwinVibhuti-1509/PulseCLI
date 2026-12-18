import { expect, test, type Page } from "@playwright/test";
import { readFileSync, readdirSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";

const files = new Map(
  [
    "index.html",
    "pulse.svg",
    "sw.js",
    ...readdirSync("dist/assets").map((f) => "assets/" + f),
  ].map((name) => [name, readFileSync("dist/" + name)] as const),
);
const mime: Record<string, string> = {
  html: "text/html",
  js: "application/javascript",
  css: "text/css",
  woff2: "font/woff2",
  svg: "image/svg+xml",
};

// Exercise RC2's failing cache behavior without requiring an archived build in CI.
// Set RC2_SW_PATH to repeat the same test with the exact original worker.
const legacy = process.env.RC2_SW_PATH
  ? readFileSync(process.env.RC2_SW_PATH)
  : `
const key = 'pulsecli-' + self.registration.scope + '|3e07dcc94fe63774';
self.oninstall = e => e.waitUntil(caches.open(key).then(c => c.add('index.html')));
self.onactivate = e => e.waitUntil(self.clients.claim());
self.onfetch = e => {
  if (e.request.mode === 'navigate') e.respondWith(caches.match('index.html'));
};
`;

function snapshot(page: Page) {
  return page.evaluate(
    () =>
      new Promise((resolve, reject) => {
        const open = indexedDB.open("pulsecli-studio");
        open.onerror = () => reject(open.error);
        open.onsuccess = () => {
          const db = open.result;
          const read = db
            .transaction("workspace")
            .objectStore("workspace")
            .get("root");
          read.onsuccess = () => {
            db.close();
            resolve(read.result);
          };
          read.onerror = () => reject(read.error);
        };
      }),
  );
}

for (const scope of ["/", "/academic/"]) {
  for (const upgrade of [false, true]) {
    test(`HTML redirect at ${scope} · ${upgrade ? "RC2 upgrade" : "first install"}`, async ({
      page,
      context,
    }) => {
      let old = upgrade;
      let redirects = 0;
      const server = createServer((req, res) => {
        const path = new URL(req.url!, "http://localhost").pathname;
        const name = path.slice(scope.length) || "index.html";
        res.setHeader("Cache-Control", "no-store");
        if (path === scope + "index.html" || path === scope + "legacy.html") {
          redirects++;
          res.writeHead(308, { Location: scope }).end();
        } else if (path.startsWith(scope) && files.has(name)) {
          res.writeHead(200, { "Content-Type": mime[name.split(".").pop()!] });
          res.end(name === "sw.js" && old ? legacy : files.get(name));
        } else res.writeHead(404).end();
      });
      await new Promise<void>((resolve) =>
        server.listen(0, "127.0.0.1", resolve),
      );
      const url =
        "http://127.0.0.1:" + (server.address() as AddressInfo).port + scope;
      const heading = page.locator("h1");
      try {
        await page.goto(url);
        await expect(heading).toHaveText("Command centre");
        const activated = () =>
          page.waitForFunction(
            () => navigator.serviceWorker.controller?.state === "activated",
          );
        await activated();
        const previous = await page.evaluate(() => caches.keys());
        if (upgrade) {
          expect(
            await page.evaluate(
              async () => (await caches.match("./index.html"))?.redirected,
            ),
          ).toBe(true);
          const second = await context.newPage();
          await expect(second.goto(url)).rejects.toThrow(/ERR_FAILED/);
          await second.close();
          await page.getByRole("button", { name: "Demo mode" }).click();
          await page
            .getByRole("button", { name: "Open local", exact: true })
            .click();
          await page.getByRole("button", { name: "Local workspace" }).waitFor();
          await page.evaluate(() => caches.open("unrelated").then(() => true));
        }
        const before = await snapshot(page);
        expect(before).toMatchObject({ mode: upgrade ? "Local" : "Demo" });
        if (upgrade) {
          old = false;
          await page.evaluate(async () => {
            const registration = await navigator.serviceWorker.ready;
            const changed = new Promise<void>((resolve) =>
              navigator.serviceWorker.addEventListener(
                "controllerchange",
                () => resolve(),
                { once: true },
              ),
            );
            await registration.update();
            await changed;
          });
          // controllerchange can precede completion of the activate event.
          await activated();
          const keys = await page.evaluate(() => caches.keys());
          expect(keys).toContain("unrelated");
          expect(keys).not.toContain(previous[0]);
        }
        expect(redirects).toBe(upgrade ? 1 : 0);
        expect(
          await page.evaluate(async () => {
            const hit = await caches.match("./");
            return hit && [hit.url, hit.status, hit.redirected];
          }),
        ).toEqual([url, 200, false]);
        for (let i = 0; i < 2; i++) {
          await page.reload();
          await expect(heading).toHaveText("Command centre");
        }
        await page.goto(url + "#forecast");
        await page.reload();
        await expect(heading).toHaveText("Forecast lab");
        await context.setOffline(true);
        await page.reload();
        await expect(heading).toHaveText("Forecast lab");
        await page.goto(url + "index.html#study");
        await expect(heading).toHaveText("Study tracker");
        expect(await snapshot(page)).toEqual(before);
        if (!upgrade) {
          // A followed redirect accidentally stored under the new key must be bypassed.
          await context.setOffline(false);
          await page.evaluate(async (key) => {
            const cache = await caches.open(key);
            const redirected = await fetch("./legacy.html");
            if (!redirected.redirected)
              throw Error("Expected a followed redirect");
            await cache.put("./", redirected);
          }, previous[0]);
          await page.goto(url);
          await expect(heading).toHaveText("Command centre");
        }
      } finally {
        server.close();
      }
    });
  }
}
