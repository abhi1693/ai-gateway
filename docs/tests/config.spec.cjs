const { test, expect } = require("@playwright/test");
const { spawnSync } = require("node:child_process");

test("docs require an explicit gateway address", () => {
  for (const value of [
    "",
    "ftp://example.org",
    "https://example.org?token=secret",
    "https://example.org/admin",
  ]) {
    const result = spawnSync(
      process.execPath,
      ["-e", 'require("./docusaurus.config.js")'],
      {
        cwd: require("node:path").join(__dirname, ".."),
        env: { ...process.env, DOCS_GATEWAY_URL: value },
        encoding: "utf8",
      },
    );
    expect(result.status).not.toBe(0);
    expect(result.stderr).toContain("DOCS_GATEWAY_URL");
  }
});
