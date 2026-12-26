// Next runs layout, page and generateStaticParams functions in build workers.
// Match the V8 snapshots to this build's exported server chunks and maps.
const fs = require("node:fs");
const path = require("node:path");
const { fileURLToPath } = require("node:url");
const { mergeScriptCovs } = require("@bcoe/v8-coverage");
const { readMap, writeReport } = require("./coverage.cjs");

const [, , input, output] = process.argv;
const server = path.resolve(__dirname, "../.next/server/chunks/ssr") + path.sep;
const scripts = new Map();
for (const name of fs.readdirSync(input)) {
  if (!name.endsWith(".json")) continue;
  const { result } = JSON.parse(
    fs.readFileSync(path.join(input, name), "utf8"),
  );
  for (const entry of result) {
    if (!entry.url.startsWith("file:")) continue;
    const file = fileURLToPath(entry.url);
    if (!file.startsWith(server) || !file.endsWith(".js")) continue;
    if (!scripts.has(file)) scripts.set(file, []);
    scripts.get(file).push(entry);
  }
}
const chunks = [];
for (const [file, entries] of scripts) {
  if (!fs.existsSync(file + ".map")) continue;
  const sourceMap = readMap(file + ".map");
  if (
    !sourceMap.sources.some(
      (name) => name.includes("/src/app/") && !name.includes("node_modules"),
    )
  )
    continue;
  const source = fs.readFileSync(file, "utf8");
  chunks.push({ ...mergeScriptCovs(entries), source, sourceMap });
}
if (!chunks.length) throw new Error("No server render snapshots found");
// Measure the server-only entry points here. Client components are already
// reported against the browser bundles by the Playwright suites.
writeReport(chunks, output, "src/app/");
