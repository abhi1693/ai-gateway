const path = require("node:path");
const { build } = require("esbuild");
const { test, expect } = require("@playwright/test");
const { writeReport } = require("./coverage.cjs");

const origin = "https://component.invalid";
const bundle = origin + "/fixture.js";

async function compile(entry, coverage) {
  const result = await build({
    entryPoints: [path.join(__dirname, entry)],
    outfile: path.join(__dirname, "fixture.js"),
    bundle: true,
    write: false,
    sourcemap: coverage ? "external" : false,
    jsx: "automatic",
    loader: { ".svg": "dataurl" },
    define: { "process.env.NODE_ENV": '"production"' },
  });
  const script = result.outputFiles.find((f) => f.path.endsWith(".js")).text;
  const map = result.outputFiles.find((f) => f.path.endsWith(".js.map"));
  return { script, sourceMap: map && JSON.parse(map.text) };
}

function componentTest(entry) {
  let compiled;
  return test.extend({
    page: async ({ page }, use, info) => {
      const directory = process.env.BROWSER_COVERAGE;
      compiled ??= compile(entry, directory);
      const { script, sourceMap } = await compiled;
      if (directory) await page.coverage.startJSCoverage();
      await page.route("**/*", (route) => {
        const url = route.request().url();
        if (url === bundle)
          return route.fulfill({
            contentType: "text/javascript",
            body: script,
          });
        if (url === origin + "/")
          return route.fulfill({
            contentType: "text/html",
            body: '<!doctype html><div id="root"></div><script src="/fixture.js"></script>',
          });
        return route.abort();
      });
      await page.goto(origin);
      await use(page);
      if (!directory || page.isClosed()) return;
      const entries = await page.coverage.stopJSCoverage();
      const chunks = entries
        .filter((item) => item.url === bundle)
        .map((item) => ({ ...item, source: script, sourceMap }));
      await writeReport(chunks, path.join(directory, info.testId));
    },
  });
}

module.exports = { componentTest, expect };
