import { readFileSync, readdirSync, writeFileSync } from "node:fs";
const notices = [];
for (const [folder, pkg] of Object.entries(
  JSON.parse(readFileSync("package-lock.json")).packages,
)) {
  if (!folder || pkg.dev) continue;
  const file = readdirSync(folder).find((f) =>
    /^(license|licence|copying)([.-].*)?$/i.test(f),
  );
  notices.push(
    folder.split("node_modules/").pop() +
      " " +
      pkg.version +
      " · " +
      pkg.license +
      "\n" +
      (file ? readFileSync(folder + "/" + file, "utf8") : pkg.resolved),
  );
  if (!file) console.warn("License text missing", folder);
}
writeFileSync("dist/THIRD_PARTY_NOTICES.txt", notices.join("\n\n---\n\n"));
