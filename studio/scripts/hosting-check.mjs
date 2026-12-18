// Serve only dist on a synthetic project path. On Windows also exercise the bundled launcher.
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { readFileSync, readdirSync } from "node:fs";
import { chromium } from "playwright";
import { setTimeout as delay } from "node:timers/promises";
const resources = new Map(
  [
    "index.html",
    "pulse.svg",
    "sw.js",
    ...readdirSync("dist/assets").map((f) => "assets/" + f),
  ].map((name) => ["/academic/" + name, readFileSync("dist/" + name)]),
);
const server = createServer((req, res) => {
  const path = req.url === "/academic/" ? "/academic/index.html" : req.url;
  if (!resources.has(path)) {
    res.writeHead(404);
    res.end();
    return;
  }
  res.writeHead(200, {
    "Content-Type": {
      html: "text/html",
      css: "text/css",
      js: "application/javascript",
      svg: "image/svg+xml",
      woff2: "font/woff2",
    }[path.split(".").pop()],
  });
  res.end(resources.get(path));
});
const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH,
  args: ["--no-proxy-server"],
});
console.log("Chromium", browser.version());
async function verify(url) {
  const page = await browser.newPage();
  page.setDefaultTimeout(12000);
  const failures = [];
  page.on("pageerror", (e) => failures.push(String(e)));
  page.on("request", (req) => {
    if (!req.url().startsWith(url)) failures.push("Unexpected origin or path");
  });
  await page.goto(url + "#forecast");
  await page.getByRole("heading", { name: "Forecast lab" }).waitFor();
  await page.waitForFunction(() => !!navigator.serviceWorker.controller);
  await page.context().setOffline(true);
  await page.reload();
  await page.getByText("Scenario controls").waitFor();
  if (failures.length) throw Error(failures.join(", "));
  await page.close();
  console.log("PASS", url, "direct route, scoped assets, offline reload");
}
let child;
try {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  await verify("http://127.0.0.1:" + server.address().port + "/academic/");
  if (process.platform === "win32") {
    child = spawn(
      "powershell.exe",
      [
        "-NoProfile",
        "-ExecutionPolicy",
        "RemoteSigned",
        "-File",
        "scripts/serve.ps1",
        "-NoBrowser",
      ],
      { windowsHide: true, stdio: "inherit" },
    );
    await delay(1800);
    if (child.exitCode !== null) throw Error("PowerShell launch failed");
    await verify("http://127.0.0.1:41819/");
  }
} finally {
  child?.kill();
  server.close();
  await browser.close();
}
