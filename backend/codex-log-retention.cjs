// Codex SQLite diagnostics are independent of ephemeral analysis threads.
// Operate only on log databases; never open authentication or thread state.
const fs = require("node:fs/promises");
const path = require("node:path");
const { isMainThread, parentPort, workerData, Worker } = require("node:worker_threads");

const MAX_ROWS = 2000;
const MAX_BYTES = 16 * 1024 * 1024;
const MAX_AGE_SECONDS = 24 * 60 * 60;

// Node's built-in SQLite binding is synchronous. Only the isolated worker
// touches it, so a busy log file cannot pause the maintenance scheduler.
function trim(filename, now) {
  const { DatabaseSync } = require("node:sqlite");
  const db = new DatabaseSync(filename);
  try {
    db.exec("PRAGMA busy_timeout = 1000");
    db.exec("PRAGMA temp_store = MEMORY");
    // A just-created database may not have completed its migrations yet.
    if (!db.prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'logs'").get()) {
      return { initializing: true };
    }
    db.exec("BEGIN IMMEDIATE");
    try {
      db.prepare("DELETE FROM logs WHERE ts < ? OR level IN ('DEBUG', 'TRACE')")
        .run(now - MAX_AGE_SECONDS);
      const boundary = db.prepare("SELECT id FROM logs ORDER BY id DESC LIMIT 1 OFFSET ?")
        .get(MAX_ROWS - 1);
      if (boundary) db.prepare("DELETE FROM logs WHERE id < ?").run(boundary.id);
      // Count actual UTF-8 body bytes too, rather than trusting estimated_bytes.
      const oversized = db.prepare(`
        SELECT id FROM (
          SELECT id, SUM(MAX(COALESCE(estimated_bytes, 0),
            COALESCE(length(CAST(feedback_log_body AS BLOB)), 0)) + 512)
            OVER (ORDER BY id DESC) AS bytes
          FROM logs
        ) WHERE bytes > ? ORDER BY id DESC LIMIT 1
      `).get(MAX_BYTES);
      if (oversized) db.prepare("DELETE FROM logs WHERE id <= ?").run(oversized.id);
      db.exec("COMMIT");
    } catch (error) {
      db.exec("ROLLBACK");
      throw error;
    }
    // A row limit alone does not shrink a previously expanded SQLite file.
    const checkpoint = db.prepare("PRAGMA wal_checkpoint(TRUNCATE)").get();
    const pageSize = db.prepare("PRAGMA page_size").get().page_size;
    const freePages = db.prepare("PRAGMA freelist_count").get().freelist_count;
    if (checkpoint.busy === 0 && freePages * pageSize >= 8 * 1024 * 1024) {
      db.exec("VACUUM");
      db.exec("PRAGMA wal_checkpoint(TRUNCATE)");
    }
    return { rows: db.prepare("SELECT COUNT(*) AS count FROM logs").get().count };
  } finally {
    db.close();
  }
}

async function retain(filename, now = Math.floor(Date.now() / 1000)) {
  const result = await new Promise((resolve, reject) => {
    const worker = new Worker(__filename, { workerData: { filename, now } });
    worker.once("message", resolve);
    worker.once("error", reject);
    worker.once("exit", (code) => {
      if (code !== 0) reject(new Error("Log worker exited unexpectedly"));
    });
  });
  if (result.initializing) return result;
  const { size: bytes } = await fs.stat(filename);
  let walBytes = 0;
  try {
    walBytes = (await fs.stat(`${filename}-wal`)).size;
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
  return { ...result, bytes, walBytes };
}

async function maintain(directory) {
  for (const entry of await fs.readdir(directory, { withFileTypes: true })) {
    if (!entry.isFile() || !/^logs_\d+\.sqlite$/.test(entry.name)) continue;
    const result = await retain(path.join(directory, entry.name));
    console.log(JSON.stringify({ event: "codex_log_retention", database: entry.name, ...result }));
  }
}

async function run(directory) {
  const entries = (await fs.readdir(directory, { withFileTypes: true }))
    .filter((entry) => entry.isDirectory() && /^\d+$/.test(entry.name));
  async function next() {
    while (entries.length) {
      const entry = entries.pop();
      try {
        await maintain(path.join(directory, entry.name));
      } catch (error) {
        console.error(JSON.stringify({ event: "codex_log_retention_failed", code: error.code || "unknown" }));
      }
    }
  }
  await Promise.all([next(), next()]);
  return setTimeout(start, 30000, directory);
}

function start(directory) {
  run(directory).catch((error) => {
    console.error(JSON.stringify({ event: "codex_log_retention_failed", code: error.code || "unknown" }));
    process.exitCode = 1;
  });
}

if (!isMainThread) {
  parentPort.postMessage(trim(workerData.filename, workerData.now));
} else if (require.main === module) {
  // Only the gateway's disposable worker tree may be pruned.
  const directory = "/run/codex/workers";
  if (process.argv[2] !== directory || require("node:fs").realpathSync(directory) !== directory) {
    throw new Error("Expected the gateway worker directory");
  }
  start(directory);
}

module.exports = { retain, maintain, run, MAX_ROWS, MAX_BYTES, MAX_AGE_SECONDS };
