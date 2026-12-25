const { defineConfig } = require("@playwright/test");
const path = require("node:path");

module.exports = defineConfig({
  testDir: "./tests",
  testMatch: "**/*.spec.cjs",
  fullyParallel: true,
  workers: process.env.CI ? 1 : 3,
  retries: 0,
  timeout: 180_000,
  forbidOnly: Boolean(process.env.CI),
  reporter: "list",
  outputDir: path.join(
    process.env.WORKSPACE_ARTIFACTS || path.join(__dirname, "diagnostics"),
    "playwright-results",
  ),
  use: {
    channel: "chrome",
    headless: true,
    trace: "retain-on-failure",
  },
});
