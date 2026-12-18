import {
  readFileSync,
  readdirSync,
  writeFileSync,
  copyFileSync,
} from "node:fs";
import { createHash } from "node:crypto";
for (const font of ["inter", "jetbrains-mono"])
  copyFileSync(
    "node_modules/@fontsource-variable/" + font + "/LICENSE",
    "dist/" + font + "-LICENSE.txt",
  );
const assets = [
  "pulse.svg",
  ...readdirSync("dist/assets")
    .sort()
    .map((f) => "assets/" + f),
];
// The directory is the public HTML URL. Some hosts redirect index.html to it.
const worker = `
const entry = self.registration.scope;
const index = new URL("index.html", entry).href;
const prefix = "pulsecli-" + entry + "|";
const version = prefix + "__REVISION__";
const files = [entry, ...${JSON.stringify(assets)}.map(f => new URL(f, entry).href)];

self.oninstall = event => event.waitUntil((async () => {
  const cache = await caches.open(version);
  await cache.addAll(files.map(url => new Request(url, {
    cache: "reload", redirect: "error"
  })));
  // Replace a broken RC2 controller only after the entire new shell is ready.
  await self.skipWaiting();
})());

self.onactivate = event => event.waitUntil((async () => {
  const keys = await caches.keys();
  await Promise.all(keys.filter(k => k.startsWith(prefix) && k !== version)
    .map(k => caches.delete(k)));
  await self.clients.claim();
})());

self.onfetch = event => {
  const request = event.request;
  if (request.method !== "GET") return;
  const path = request.url.split("#")[0].split("?")[0];
  const key = path === index ? entry : path;
  if (!files.includes(key)) return;
  event.respondWith((async () => {
    const cache = await caches.open(version);
    const hit = await cache.match(key);
    // Navigations use manual redirect handling and cannot consume a followed redirect.
    if (hit?.ok && !hit.redirected) return hit;
    return fetch(request);
  })());
};
`;
const hash = createHash("sha256");
hash.update(worker);
for (const path of ["index.html", ...assets])
  hash.update(readFileSync("dist/" + path));
writeFileSync(
  "dist/sw.js",
  worker.replace("__REVISION__", hash.digest("hex").slice(0, 16)),
);

import "./notices.mjs";
