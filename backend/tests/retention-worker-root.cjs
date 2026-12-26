// CLI preload. Keep the fixed production root isolated from all test reads.
const fs = require("node:fs");
const resolve = fs.realpathSync;
fs.realpathSync = (file, ...args) =>
  file === "/run/codex/workers"
    ? process.env.FIXTURE_CANONICAL_ROOT
    : resolve(file, ...args);
fs.promises.readdir = async () => {
  throw Object.assign(new Error("Worker root disappeared"), { code: "ENOENT" });
};
