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

test("regeneration replaces stale operation files without overwriting linked files", ({}, info) => {
  const fs = require("node:fs");
  const path = require("node:path");
  const root = info.outputDir;
  const generator = info.outputPath("src/openapi/generate.js");
  const operations = info.outputPath("content/operations");
  const original = info.outputPath("original.json");
  fs.mkdirSync(path.dirname(generator), { recursive: true });
  fs.mkdirSync(operations, { recursive: true });
  fs.mkdirSync(path.join(root, "static"));
  fs.copyFileSync(require.resolve("../src/openapi/generate"), generator);
  fs.writeFileSync(path.join(root, "static/inference.openapi.json"), '{"paths":{},"tags":[]}');
  fs.writeFileSync(original, "original");
  fs.symlinkSync(original, path.join(operations, "groups.json"));

  require(generator)();

  expect(fs.readFileSync(original, "utf8")).toBe("original");
  expect(fs.readFileSync(path.join(operations, "groups.json"), "utf8")).toBe("{}");
});
