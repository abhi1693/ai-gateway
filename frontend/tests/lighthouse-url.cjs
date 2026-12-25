const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const reports = path.join(root, "diagnostics", "lighthouse", "public-fixture");
const document =
  '<!doctype html><html lang="en"><head><meta charset="utf-8">' +
  '<title>Public audit fixture</title><meta name="viewport" content="width=device-width, initial-scale=1">' +
  "</head><body><main><h1>Public audit fixture</h1></main></body></html>";

async function main() {
  const server = http.createServer((request, response) => {
    response.setHeader("content-type", "text/html; charset=utf-8");
    response.end(document);
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const url = `http://127.0.0.1:${server.address().port}/?sample=1`;
  fs.rmSync(reports, { recursive: true, force: true });
  try {
    for (const [name, option, categories] of [
      [
        "selected",
        "--categories=seo,agentic-browsing",
        ["agentic-browsing", "seo"],
      ],
      [
        "all",
        "--categories=all",
        [
          "accessibility",
          "agentic-browsing",
          "best-practices",
          "performance",
          "seo",
        ],
      ],
    ]) {
      const output = path.join(reports, name);
      const child = spawn(
        process.execPath,
        [path.join(__dirname, "lighthouse.cjs"), option, url],
        {
          cwd: root,
          env: {
            ...process.env,
            LIGHTHOUSE_REPORT_DIR: output,
            LIGHTHOUSE_COOKIE: "must-not-leak-to-public-url",
            LIGHTHOUSE_COOKIE_NAME: "private-session",
            LIGHTHOUSE_ORIGIN: "https://private.invalid",
          },
          stdio: "inherit",
        },
      );
      const code = await new Promise((resolve) => child.on("close", resolve));
      assert.equal(code, 0);
      for (const device of ["mobile", "desktop"]) {
        const files = fs
          .readdirSync(path.join(output, device))
          .filter((name) => /^lhr-.*\.json$/.test(name));
        assert.equal(files.length, 3);
        for (const file of files) {
          const report = fs.readFileSync(
            path.join(output, device, file),
            "utf8",
          );
          const result = JSON.parse(report);
          assert.equal(result.requestedUrl, url);
          assert.deepEqual(
            Object.keys(result.categories).sort((left, right) =>
              left.localeCompare(right),
            ),
            categories,
          );
          assert(!report.includes("must-not-leak-to-public-url"));
        }
      }
    }
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
