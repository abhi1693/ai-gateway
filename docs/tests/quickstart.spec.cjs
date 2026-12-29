const { test, expect } = require("@playwright/test");
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const script = path.resolve(__dirname, "../quickstart.sh");

function setup(
  dir,
  issuer = "https://login.example.org",
  client = "demo-client",
) {
  return spawnSync("bash", [script], {
    cwd: dir,
    input: issuer + "\n" + client + "\n",
    encoding: "utf8",
  });
}

test.beforeEach(({}, info) => {
  fs.mkdirSync(info.outputDir, { recursive: true });
  fs.writeFileSync(info.outputPath("compose.yaml"), "services: {}\n");
});

test.afterEach(({}, info) => {
  fs.rmSync(info.outputPath(".env"), { force: true });
});

test("a fresh checkout gets private credentials and ZITADEL sign-in settings", ({}, info) => {
  const file = info.outputPath(".env");
  const result = setup(info.outputDir);
  expect(result.status, result.stderr).toBe(0);
  const fd = fs.openSync(file, "r");
  let env;
  try {
    expect(fs.fstatSync(fd).mode & 0o777).toBe(0o600);
    env = fs.readFileSync(fd, "utf8");
  } finally {
    fs.closeSync(fd);
  }
  expect(env).toContain("OIDC_ISSUER=https://login.example.org");
  expect(env).toContain("DOCS_GATEWAY_URL=http://localhost:4501");
  expect(env).toContain("OIDC_CLIENT_ID=demo-client");
  expect(env).toMatch(/^DB_PASSWORD=[a-f0-9]{64}$/m);
  expect(env).toMatch(/^CREDENTIAL_ENCRYPTION_KEY=[A-Za-z0-9_-]{43}=$/m);
});

test("running setup again preserves existing credentials", ({}, info) => {
  const file = info.outputPath(".env");
  fs.writeFileSync(file, "DB_PASSWORD=already-configured\n");
  const result = setup(info.outputDir);
  expect(result.status).not.toBe(0);
  expect(result.stderr).toContain(".env already exists");
  expect(fs.readFileSync(file, "utf8")).toBe(
    "DB_PASSWORD=already-configured\n",
  );
});

test("invalid sign-in settings leave no partial installation", ({}, info) => {
  for (const [issuer, client] of [
    ["http://login.example.org", "demo-client"],
    ["https://login.example.org", ""],
  ]) {
    const result = setup(info.outputDir, issuer, client);
    expect(result.status).not.toBe(0);
    expect(result.stderr).toContain("ZITADEL");
    expect(fs.existsSync(info.outputPath(".env"))).toBe(false);
  }
});
