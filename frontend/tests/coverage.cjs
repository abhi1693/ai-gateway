const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "..");

// Turbopack uses indexed source maps with independent, hashed filenames.
// Resolve only local build artifacts, never a URL from the page.
function attachMap(entry) {
  const chunk = path.basename(new URL(entry.url).pathname);
  const directory = path.join(root, "out/_next/static/chunks");
  entry.source = fs.readFileSync(path.join(directory, chunk), "utf8");
  const match = /sourceMappingURL=([\w.-]+\.js\.map)\s*$/.exec(entry.source);
  if (!match) return false;
  const file = path.join(directory, match[1]);
  const { AnyMap, encodedMap } = require("@jridgewell/trace-mapping");
  entry.sourceMap = encodedMap(
    AnyMap(JSON.parse(fs.readFileSync(file, "utf8"))),
  );
  return true;
}

module.exports = async function collectCoverage(page, name) {
  const directory = process.env.BROWSER_COVERAGE;
  if (!directory) return;
  // V8 discards execution counts when a document is replaced. Take a
  // snapshot at each UI checkpoint as well as at the end of the test.
  const session = await page.context().newCDPSession(page);
  await session.send("Profiler.enable");
  await session.send("Profiler.startPreciseCoverage", {
    callCount: true,
    detailed: true,
  });
  const scripts = new Map();
  async function snapshot() {
    const { result } = await session.send("Profiler.takePreciseCoverage");
    for (const entry of result) {
      if (!/\/_next\/static\/chunks\/[\w.-]+\.js(?:\?|$)/.test(entry.url))
        continue;
      const file = new URL(entry.url).pathname;
      if (!scripts.has(file)) scripts.set(file, []);
      scripts.get(file).push(entry);
    }
  }
  async function finish() {
    await snapshot();
    await session.detach();
    const { mergeScriptCovs } = require("@bcoe/v8-coverage");
    const chunks = Array.from(scripts.values(), (entries) =>
      mergeScriptCovs(entries),
    ).filter(attachMap);
    const { CoverageReport } = require("monocart-coverage-reports");
    const outputDir = path.join(directory, name);
    const report = new CoverageReport({
      outputDir,
      reports: [["lcovonly", { projectRoot: path.dirname(root) }]],
      sourcePath: (file) =>
        file.includes("node_modules")
          ? file
          : file.replace(/^.*?\/src\//, "src/"),
      sourceFilter: (file) =>
        file.startsWith("src/") &&
        /\.tsx?$/.test(file) &&
        fs.existsSync(path.join(root, file)),
    });
    await report.add(chunks);
    await report.generate();
    const lcov = fs.readFileSync(path.join(outputDir, "lcov.info"), "utf8");
    if (!lcov.includes("SF:frontend/src/"))
      throw new Error("Missing TypeScript coverage for " + name);
  }
  return { snapshot, finish };
};
