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
  entry.sourceMap = readMap(file);
  // Turbopack emits import-only loaders without a single original source.
  // A map with no sources would report the hashed loader URL as a source file.
  return entry.sourceMap.sources.length > 0;
}

function readMap(file) {
  const { AnyMap, encodedMap } = require("@jridgewell/trace-mapping");
  return encodedMap(AnyMap(JSON.parse(fs.readFileSync(file, "utf8"))));
}

async function writeReport(chunks, outputDir, sourceRoot = "src/") {
  const { CoverageReport } = require("monocart-coverage-reports");
  const report = new CoverageReport({
    outputDir,
    reports: [["lcovonly", { projectRoot: path.dirname(root) }]],
    sourcePath: (file) =>
      file.includes("node_modules")
        ? file
        : decodeURIComponent(file).replace(/^.*?\/src\//, "src/"),
    sourceFilter: (file) =>
      file.startsWith(sourceRoot) &&
      /\.tsx?$/.test(file) &&
      file !== "src/lib/api/generated.ts" &&
      fs.existsSync(path.join(root, file)),
  });
  await report.add(chunks);
  await report.generate();
  const lcov = fs.readFileSync(path.join(outputDir, "lcov.info"), "utf8");
  if (/^SF:.*\/_next\/static\/chunks\//m.test(lcov))
    throw new Error("A generated chunk has no source mapping");
  if (!lcov.includes("SF:frontend/src/"))
    throw new Error("Missing TypeScript coverage for " + outputDir);
}

async function watchDocumentChanges(page, session, snapshot) {
  // Taking precise coverage resets V8's counters. A history update can run
  // in the middle of a branch, splitting its counts across two snapshots.
  // Flush just before the browser leaves the current document instead.
  await session.send("Page.enable");
  let documentVersion = 0;
  session.on("Page.frameNavigated", ({ frame }) => {
    if (!frame.parentId) documentVersion++;
  });
  await session.send("Debugger.enable");
  const breakpoint = { eventName: "coverage-checkpoint" };
  await session.send("DOMDebugger.setEventListenerBreakpoint", breakpoint);
  await page.addInitScript((eventName) => {
    window.addEventListener(eventName, () => undefined);
    window.navigation.addEventListener("navigate", (event) => {
      if (!event.destination.sameDocument)
        window.dispatchEvent(new Event(eventName));
    });
  }, breakpoint.eventName);
  const navigations = [];
  function onPause() {
    const version = documentVersion;
    navigations.push(
      snapshot().finally(async () => {
        // Traversing browser history can replace the document during a
        // snapshot. A replacement has no paused script to resume.
        if (version === documentVersion) await session.send("Debugger.resume");
      }),
    );
  }
  session.on("Debugger.paused", onPause);
  return async function stop() {
    // The destination may still be handling a redirect when its URL matches.
    // Stop accepting pauses and finish every resume before detaching.
    await session.send("DOMDebugger.removeEventListenerBreakpoint", breakpoint);
    session.off("Debugger.paused", onPause);
    await Promise.all(navigations);
  };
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
  const stop = await watchDocumentChanges(page, session, snapshot);
  async function finish() {
    await stop();
    await snapshot();
    await session.detach();
    const { mergeScriptCovs } = require("@bcoe/v8-coverage");
    const chunks = Array.from(scripts.values(), (entries) =>
      mergeScriptCovs(entries),
    ).filter(attachMap);
    await writeReport(chunks, path.join(directory, name));
  }
  return { snapshot, finish };
};

module.exports.readMap = readMap;
module.exports.writeReport = writeReport;
module.exports.watchDocumentChanges = watchDocumentChanges;
