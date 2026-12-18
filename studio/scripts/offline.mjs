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
const paths = [
  "index.html",
  "pulse.svg",
  ...readdirSync("dist/assets").map((f) => "assets/" + f),
];
const hash = createHash("sha256");
for (const path of paths) hash.update(readFileSync("dist/" + path));
writeFileSync(
  "dist/sw.js",
  `
const prefix='pulsecli-'+self.registration.scope+'|'
const version=prefix+'${hash.digest("hex").slice(0, 16)}'
const files=${JSON.stringify(paths)}.map(f=>new URL(f,self.registration.scope).href)
self.oninstall=e=>e.waitUntil(caches.open(version).then(c=>c.addAll(files)))
self.onactivate=e=>e.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith(prefix)&&k!==version).map(k=>caches.delete(k)))).then(()=>self.clients.claim()))
self.onfetch=e=>{
 const path=e.request.url.split('#')[0].split('?')[0]
 const url=path===self.registration.scope?files[0]:path
 if(e.request.method==='GET'&&files.includes(url))e.respondWith(caches.open(version).then(c=>c.match(url)).then(r=>r||fetch(e.request)))
}
`,
);

import "./notices.mjs";
