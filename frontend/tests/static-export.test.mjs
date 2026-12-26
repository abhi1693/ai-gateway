import assert from "node:assert/strict";
import test from "node:test";

test("public exports omit browser source maps and CI can opt in for coverage", async (t) => {
  const previous = process.env.BROWSER_COVERAGE;
  t.after(() => {
    if (previous === undefined) delete process.env.BROWSER_COVERAGE;
    else process.env.BROWSER_COVERAGE = previous;
  });
  delete process.env.BROWSER_COVERAGE;
  const { default: shipped } = await import("../next.config.ts?release");
  assert.equal(shipped.output, "export");
  assert.equal(shipped.productionBrowserSourceMaps, false);
  process.env.BROWSER_COVERAGE = "1";
  const { default: measured } = await import("../next.config.ts?ci");
  assert.equal(measured.productionBrowserSourceMaps, true);
  assert.equal(measured.output, shipped.output);
});
