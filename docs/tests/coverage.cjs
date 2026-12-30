const fs = require("node:fs");
const { test: base, expect } = require("@playwright/test");

const test = base.extend({
  page: async ({ page }, use, info) => {
    await use(page);
    if (!process.env.DOCS_COVERAGE) return;
    const coverage = await page.evaluate(() => window.__coverage__);
    if (!coverage) throw new Error("Missing browser coverage for " + info.title);
    fs.writeFileSync(info.outputPath("browser.json"), JSON.stringify(coverage));
  },
});

module.exports = { test, expect };
