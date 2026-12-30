const { defineConfig } = require("@playwright/test");

const baseURL = "http://127.0.0.1:4282/ai-gateway/";

module.exports = defineConfig({
  testDir: "./tests",
  fullyParallel: true,
  outputDir: "../artifacts/docs-playwright",
  use: { baseURL, channel: "chrome" },
  webServer: {
    command: "npm run serve -- --host 127.0.0.1 --port 4282 --no-open",
    url: baseURL,
    gracefulShutdown: { signal: "SIGTERM", timeout: 5000 },
  },
});
