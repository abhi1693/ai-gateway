const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { DatabaseSync } = require("node:sqlite");
const test = require("node:test");
const { retain, maintain, run, MAX_ROWS, MAX_BYTES, MAX_AGE_SECONDS } = require("../codex-log-retention.cjs");

function fixture(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "router-log-retention-"));
  const filename = path.join(directory, "logs_2.sqlite");
  const db = new DatabaseSync(filename);
  db.exec(`PRAGMA journal_mode=WAL;
    CREATE TABLE logs (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL,
      level TEXT NOT NULL, feedback_log_body TEXT, estimated_bytes INTEGER NOT NULL DEFAULT 0);
    CREATE INDEX idx_logs_ts ON logs(ts DESC);
    CREATE TABLE _sqlx_migrations(version INTEGER PRIMARY KEY);
    INSERT INTO _sqlx_migrations VALUES (1);`);
  t.after(() => { db.close(); fs.rmSync(directory, { recursive: true, force: true }); });
  return { directory, filename, db, insert: db.prepare("INSERT INTO logs(ts,level,feedback_log_body,estimated_bytes) VALUES (?,?,?,?)") };
}

test("removes verbose and expired records while preserving recent operational logs and schema", async (t) => {
  const { filename, db, insert } = fixture(t);
  const now = Math.floor(Date.now() / 1000);
  for (const level of ["DEBUG", "TRACE", "INFO", "WARN", "ERROR"]) insert.run(now, level, "message", 7);
  insert.run(now - MAX_AGE_SECONDS - 1, "ERROR", "old", 3);
  await retain(filename, now);
  assert.deepEqual(db.prepare("SELECT level FROM logs ORDER BY id").all().map(r => r.level), ["INFO", "WARN", "ERROR"]);
  assert.equal(db.prepare("SELECT version FROM _sqlx_migrations").get().version, 1);
});

test("keeps the newest rows and reclaims physical space under the byte budget", async (t) => {
  const { filename, db, insert } = fixture(t);
  const now = Math.floor(Date.now() / 1000);
  db.exec("BEGIN");
  for (let i = 0; i < MAX_ROWS + 50; i++) insert.run(now, "INFO", "small", 5);
  db.exec("COMMIT");
  await retain(filename, now);
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM logs").get().n, MAX_ROWS);
  assert.equal(db.prepare("SELECT MIN(id) AS id FROM logs").get().id, 51);
  db.exec("BEGIN");
  // Deliberately incorrect estimates must not bypass the actual body-byte cap.
  for (let i = 0; i < 400; i++) insert.run(now, "WARN", "x".repeat(128 * 1024), 1);
  db.exec("COMMIT; PRAGMA wal_checkpoint(TRUNCATE)");
  assert.ok(fs.statSync(filename).size > 40 * 1024 * 1024);
  const result = await retain(filename, now);
  assert.ok(db.prepare("SELECT SUM(length(CAST(feedback_log_body AS BLOB)) + 512) AS n FROM logs").get().n <= MAX_BYTES);
  assert.ok(result.bytes < 24 * 1024 * 1024);
  assert.equal(result.walBytes, 0);
});

test("a concurrent writer causes a bounded retry without deleting committed records", async (t) => {
  const { filename, db, insert } = fixture(t);
  insert.run(Math.floor(Date.now() / 1000), "DEBUG", "message", 7);
  db.exec("BEGIN IMMEDIATE");
  await assert.rejects(retain(filename), /locked/);
  db.exec("ROLLBACK");
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM logs").get().n, 1);
  assert.equal((await retain(filename)).rows, 0);
});

test("maintenance preserves authentication and other state", async (t) => {
  const { directory } = fixture(t);
  const preserved = ["auth.json", "config.toml", "state_5.sqlite", "models_cache.json"];
  for (const name of preserved) fs.writeFileSync(path.join(directory, name), "preserve exactly");
  await maintain(directory);
  for (const name of preserved) {
    assert.equal(fs.readFileSync(path.join(directory, name), "utf8"), "preserve exactly");
  }
});

test("the retention CLI rejects an arbitrary absolute directory", (t) => {
  const { directory } = fixture(t);
  const script = require.resolve("../codex-log-retention.cjs");
  const result = spawnSync(process.execPath, [script, directory], { encoding: "utf8", timeout: 5000 });
  assert.ifError(result.error);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Expected the gateway worker directory/);
});

test("worker maintenance visits numeric directories and prunes their logs", async (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "router-workers-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  for (const name of ["1", "2"]) {
    const directory = path.join(root, name);
    fs.mkdirSync(directory);
    const db = new DatabaseSync(path.join(directory, "logs_2.sqlite"));
    db.exec(`CREATE TABLE logs (id INTEGER PRIMARY KEY, ts INTEGER NOT NULL,
      level TEXT NOT NULL, feedback_log_body TEXT, estimated_bytes INTEGER NOT NULL DEFAULT 0);
      INSERT INTO logs(ts, level, feedback_log_body) VALUES (0, 'DEBUG', 'expired');`);
    db.close();
  }
  fs.mkdirSync(path.join(root, "ignore"));

  const timer = await run(root);
  clearTimeout(timer);
  for (const name of ["1", "2"]) {
    const db = new DatabaseSync(path.join(root, name, "logs_2.sqlite"));
    assert.equal(db.prepare("SELECT COUNT(*) AS n FROM logs").get().n, 0);
    db.close();
  }
});

test("maintenance waits for the log table to be initialized", async (t) => {
  const { filename, db } = fixture(t);
  db.exec("DROP TABLE logs");
  assert.deepEqual(await retain(filename), { initializing: true });
  assert.equal(db.prepare("SELECT version FROM _sqlx_migrations").get().version, 1);
});

test("a schema error rolls back earlier deletions", async (t) => {
  const { filename, db, insert } = fixture(t);
  insert.run(0, "DEBUG", "expired", 7);
  db.exec("ALTER TABLE logs RENAME COLUMN estimated_bytes TO renamed");
  await assert.rejects(retain(filename), /estimated_bytes/);
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM logs").get().n, 1);
});

test("unexpected WAL access errors are reported to the caller", async (t) => {
  const { filename } = fixture(t);
  const promises = require("node:fs/promises");
  const stat = promises.stat;
  t.mock.method(promises, "stat", async (file) => {
    if (file === filename + "-wal") throw Object.assign(new Error("denied"), { code: "EACCES" });
    return stat(file);
  });
  await assert.rejects(retain(filename), { code: "EACCES" });
});

test("one corrupt database does not stop scheduled maintenance or expose log data", async (t) => {
  const { directory } = fixture(t);
  fs.mkdirSync(path.join(directory, "1"));
  fs.writeFileSync(path.join(directory, "1/logs_1.sqlite"), "sensitive fixture");
  const errors = [];
  t.mock.method(console, "error", (line) => errors.push(JSON.parse(line)));
  const timer = await run(directory);
  clearTimeout(timer);
  assert.deepEqual(errors, [{ event: "codex_log_retention_failed", code: "ERR_SQLITE_ERROR" }]);
});

test("an unclassified maintenance error is redacted", async (t) => {
  const { directory } = fixture(t);
  fs.mkdirSync(path.join(directory, "1"));
  const promises = require("node:fs/promises");
  const readdir = promises.readdir;
  t.mock.method(promises, "readdir", (file, ...args) => {
    if (file === directory) return readdir(file, ...args);
    throw new Error("private worker path");
  });
  const errors = [];
  t.mock.method(console, "error", (line) => errors.push(JSON.parse(line)));
  clearTimeout(await run(directory));
  assert.deepEqual(errors, [{ event: "codex_log_retention_failed", code: "unknown" }]);
});

test("the CLI rejects a redirected root and reports a worker tree lost after validation", () => {
  const script = require.resolve("../codex-log-retention.cjs");
  const directory = "/run/codex/workers";
  for (const canonical of [directory, "/redirected"]) {
    const preload = require.resolve("./retention-worker-root.cjs");
    const result = spawnSync(process.execPath, ["--require", preload, script, directory], {
      env: { ...process.env, FIXTURE_CANONICAL_ROOT: canonical },
      encoding: "utf8",
      timeout: 5000,
    });
    assert.ifError(result.error);
    assert.equal(result.status, 1);
    if (canonical === directory) {
      assert.deepEqual(JSON.parse(result.stderr), { event: "codex_log_retention_failed", code: "ENOENT" });
    } else {
      assert.match(result.stderr, /Expected the gateway worker directory/);
    }
  }
});
