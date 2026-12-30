const fs = require("node:fs");
const { test: base, expect } = require("@playwright/test");

const test = base.extend({
  page: async ({ page }, use, info) => {
    // Keep browser tests out of the production analytics container.
    await page.route("https://www.googletagmanager.com/**", (route) =>
      route.fulfill({ contentType: "application/javascript", body: "" }),
    );
    await use(page);
    if (!process.env.DOCS_COVERAGE) return;
    const coverage = await page.evaluate(() => window.__coverage__);
    if (!coverage) throw new Error("Missing browser coverage for " + info.title);
    fs.writeFileSync(info.outputPath("browser.json"), JSON.stringify(coverage));
  },
});

module.exports = { test, expect };
