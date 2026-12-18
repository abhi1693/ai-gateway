const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const test = require("node:test");
const script = path.join(__dirname, "../runtime/codex-retention-health.sh");

for (const [name, value, expected] of [
  ["fresh marker", () => String(Date.now()), 0],
  ["fresh newline marker", () => `${Date.now()}\n`, 0],
  ["old marker", () => String(Date.now() - 100000), 1],
  ["future marker", () => String(Date.now() + 60000), 1],
  ["missing marker", () => null, 1],
  ["empty marker", () => "", 1],
  ["non-number", () => "not-a-time", 1],
  ["oversized number", () => "9".repeat(40), 1],
  ["octal-looking input", () => "0000000000008", 1],
]) {
  test(`native retention health handles ${name}`, () => {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), "retention-health-"));
    const marker = path.join(directory, "health");
    try {
      const contents = value();
      if (contents !== null) fs.writeFileSync(marker, contents);
      const result = spawnSync("sh", [script, marker], { encoding: "utf8", timeout: 1000 });
      assert.equal(result.status, expected);
      assert.equal(result.stdout, "");
      assert.equal(result.stderr, "");
    } finally { fs.rmSync(directory, { recursive: true, force: true }); }
  });
}
