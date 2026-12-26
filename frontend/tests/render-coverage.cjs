// Next runs layout, page and generateStaticParams functions in build workers.
// Match the V8 snapshots to this build's exported server chunks and maps.
const fs = require("node:fs");
const path = require("node:path");
const { fileURLToPath } = require("node:url");
const { mergeScriptCovs } = require("@bcoe/v8-coverage");
const { readMap, writeReport } = require("./coverage.cjs");

const { execFileSync } = require("node:child_process");
const { tmpdir } = require("node:os");
const output = path.resolve(__dirname, "../diagnostics/render");
const server = path.resolve(__dirname, "../.next/server/chunks/ssr") + path.sep;

function snapshots(input) {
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
  return scripts;
}

async function report(input) {
  const scripts = snapshots(input);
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
  await writeReport(chunks, output, "src/app/");
}

async function build() {
  const input = fs.mkdtempSync(path.join(tmpdir(), "gateway-render-"));
  try {
    execFileSync(
      process.execPath,
      [require.resolve("next/dist/bin/next"), "build"],
      {
        cwd: path.resolve(__dirname, ".."),
        stdio: "inherit",
        env: { ...process.env, NODE_V8_COVERAGE: input, BROWSER_COVERAGE: "1" },
      },
    );
    await report(input);
  } finally {
    fs.rmSync(input, { recursive: true, force: true });
  }
}

build().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
