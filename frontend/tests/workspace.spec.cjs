const { test } = require("@playwright/test");
const { capture, sizes } = require("./workspace.cjs");

for (const [width, height] of sizes) {
  test(`workspace journey at ${width}px`, async ({ browser }) => {
    await capture(browser, width, height);
  });
}
