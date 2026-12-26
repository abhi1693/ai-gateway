const { test, expect } = require("./screen.cjs");
const { choose } = require("./combobox.cjs");
const {
  accountQuota,
  oauthAccount,
  error,
  decisionProvider,
} = require("./app-data.ts");
const { saved } = require("./catalog-data.ts");
const base = "/providers/connections";
const usage = "**/providers/personal/usage";

test("subscription limits distinguish spent, unreported and expired windows", async ({
  page,
  app,
}) => {
  const now = Date.UTC(2026, 5, 1) / 1000;
  await page.clock.install({ time: now * 1000 });
  await page.route(usage, (route) =>
    route.fulfill({ json: accountQuota(now) }),
  );
  await app.open(base + "/codex-personal");
  await expect(page.getByText(/ordinary usage is unavailable/)).toBeVisible();
  await expect(page.getByText(/Reset credits available · 0/)).toBeVisible();
  await expect(page.getByText(/Resets in 2d 0h ·/)).toBeVisible();
  await expect(page.getByText(/Resets in 1d 1h 1m/)).toHaveCount(2);
  await expect(page.getByText(/Resets in 1h 1m/)).toBeVisible();
  await expect(
    page.getByRole("progressbar", { name: "Weekly limit remaining" }),
  ).toHaveAttribute("value", "5");
  await expect(
    page.getByRole("progressbar", { name: /Burst/ }),
  ).toHaveAttribute("value", "24");
  await expect(page.getByText("Unknown", { exact: true })).toBeVisible();
  await expect(page.getByText(/Reset time passed/)).toHaveCount(1);
  await page.clock.fastForward(130000);
  await expect(page.getByText(/Reset time passed/)).toHaveCount(2);
  await expect(page.getByRole("progressbar", { name: /Burst/ })).toHaveCount(0);
});

test("a failed refresh retains the last known limits and reports the stale data", async ({
  app,
  page,
}) => {
  await page.clock.install();
  const quota = accountQuota(Math.floor(Date.now() / 1000));
  await page.route(usage, (r) => r.fulfill({ json: quota }), { times: 1 });
  await app.open(base + "/codex-personal");
  await expect(page.getByText("Weekly limit", { exact: true })).toBeVisible();
  await page.route(usage, (r) =>
    r.fulfill({ status: 503, json: error("Unavailable") }),
  );
  await page.clock.fastForward(61000);
  await expect(app.error("Showing the last report")).toBeVisible();
  await expect(page.getByText("Weekly limit", { exact: true })).toBeVisible();
});

test("health distinguishes credential, permission and recovering connections", async ({
  page,
  app,
}) => {
  app.data.circuits.personal = [
    {
      model: null,
      state: "open",
      failures: 1,
      reason: "authentication",
      retry_at: 1234567,
    },
    {
      model: "pro",
      state: "half_open",
      failures: 2,
      reason: "forbidden",
      retry_at: null,
    },
    {
      model: "mini",
      state: "open",
      failures: 0,
      reason: "server_error",
      retry_at: null,
    },
  ];
  app.data.features.personal = { circuit_breaker: { scope: "connection" } };
  app.data.projects = { project: ["codex"], fallback: ["codex"] };
  app.data.pins = { project: "another", fallback: "personal" };
  await page.route(usage, (r) =>
    r.fulfill({ status: 503, json: error("Unavailable") }),
  );
  await page.route("**/api/workspace/models?*", (r) =>
    r.fulfill({
      json: [{ source: "codex/personal", error: "worker unavailable" }],
    }),
  );
  await app.open(base + "/codex-personal");
  await expect(app.error("Usage is temporarily unavailable.")).toBeVisible();
  await expect(page.getByText("Per connection", { exact: true })).toBeVisible();
  await expect(page.getByText("fallback", { exact: true })).toBeVisible();
  const table = page.getByRole("table", { name: /circuit breakers/i });
  await expect(table).toContainText("Check credentials");
  await expect(table).toContainText("Check access");
  await expect(table).toContainText("Next request");
  await expect(table).toContainText("2 failures");
  await expect(page.getByText(/Reconnect the account/)).toBeVisible();
});

test("OAuth callbacks are shown once and only confirm a matching connection", async ({
  page,
  app,
}) => {
  const path = base + "/provider-cloud";
  app.data.providers.cloud = oauthAccount("gemini");
  app.data.features.cloud = { circuit_breaker: { enabled: false } };
  await app.open(path + "?oauth=reconnected&view=compact");
  await expect(
    page.getByText("Provider reconnected.", { exact: true }),
  ).toBeVisible();
  await expect(page).toHaveURL(/provider-cloud\?view=compact$/);
  await expect(page.getByText("Off", { exact: true })).toBeVisible();
  await app.snapshot();
  await app.open(path + "?oauth=connected");
  await expect(
    page.getByText("Provider connected.", { exact: true }),
  ).toBeVisible();
  await app.snapshot();
  await app.open(base + "/provider-deleted?oauth=connected");
  await expect(page).toHaveURL(/provider-deleted$/);
  await expect(
    page.getByText("Provider connected.", { exact: true }),
  ).toHaveCount(0);
});

for (const [reason, provider] of [
  ["failed", "Google"],
  ["openrouter_failed", "OpenRouter"],
]) {
  test(
    provider + " failure is cleared from history and explained to the user",
    async ({ app, page }) => {
      await app.open(base + "?oauth=" + reason);
      await expect(app.error(provider + " authorization failed")).toBeVisible();
      await expect(page).toHaveURL(/\/providers\/connections$/);
    },
  );
}

test("a managed account omits disconnect and keeps feature editing available", async ({
  app,
  page,
}) => {
  app.data.managed_accounts = ["shared"];
  await app.open(base + "/codex-shared");
  await expect(
    page.getByText("Operator managed", { exact: true }),
  ).toBeVisible();
  await expect(app.button("Disconnect shared?")).toHaveCount(0);
  await app.snapshot();
  await app.open(base + "/codex-shared/edit");
  await expect(
    page.getByRole("heading", { name: "Edit shared" }),
  ).toBeVisible();
  await expect(page.getByLabel("Account name", { exact: true })).toHaveCount(0);
});

test("a missing catalog entry cannot be used to edit old OAuth credentials", async ({
  app,
  page,
}) => {
  app.data.providers.old = oauthAccount("gemini");
  app.data.provider_catalog = app.data.provider_catalog.filter(
    (p) => p.id !== "gemini",
  );
  await app.open(base + "/provider-old/edit");
  await expect(
    page.getByText(/Account settings are unavailable/),
  ).toBeVisible();
});

test("disconnecting a subscription from its detail page returns to its provider", async ({
  app,
  page,
}) => {
  await app.open(base + "/codex-personal");
  await app.button("Disconnect personal?").click();
  await expect(page.getByText(/removes the saved ChatGPT login/)).toBeVisible();
  await page.route("**/api/workspace/subscriptions/personal", (route) => {
    expect(route.request().method()).toBe("DELETE");
    app.data.subscriptions = [];
    return route.fulfill({ status: 204 });
  });
  await app.snapshot();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Disconnect", exact: true })
    .click();
  await expect(page).toHaveURL(/\/providers\/connections\?provider=openai$/);
  await expect(
    page.getByText("Provider account disconnected.", { exact: true }),
  ).toBeVisible();
});

test("a managed provider saves only explicit feature overrides and retains recovery settings after a rejection", async ({
  page,
  app,
}) => {
  app.data.managed_accounts = ["shared"];
  app.data.features.shared = {
    defaults: { streaming: false, web_search: true },
    circuit_breaker: { enabled: false },
  };
  const saves = [];
  await page.route("**/api/workspace/features/shared", (route) => {
    const request = route.request();
    expect(request.method()).toBe("PUT");
    expect(request.headers()["x-csrf-token"]).toBe(app.data.csrf_token);
    const body = request.postDataJSON();
    saves.push(body);
    if (saves.length === 1)
      return route.fulfill({
        status: 403,
        json: error("Feature change refused"),
      });
    app.data.features.shared = {
      defaults: body.flags,
      circuit_breaker: body.circuit_breaker,
    };
    app.data.revision++;
    return route.fulfill({ json: saved(app.data.revision) });
  });
  await app.open(base + "/codex-shared/edit");
  const feature = (name) => page.getByRole("combobox", { name, exact: true });
  await expect(feature("Streaming")).toHaveAttribute("data-value", "block");
  await choose(feature("Streaming"), "");
  await choose(feature("Source image editing"), "block");
  const save = app.button("Save features");
  await save.click();
  await expect(app.error("Feature change refused")).toBeVisible();
  await expect(feature("Recovery policy")).toHaveAttribute("data-value", "off");
  await expect(feature("Source image editing")).toHaveAttribute(
    "data-value",
    "block",
  );
  await save.click();
  await expect(page.getByText("Feature settings saved.")).toBeVisible();
  const change = {
    revision: 7,
    flags: { web_search: true, image_editing: false },
    circuit_breaker: { enabled: false },
  };
  expect(saves).toEqual([change, change]);
  await app.snapshot();
  await app.open(base + "/codex-shared");
  await expect(
    page.getByText(/Source image editing is required for masks/),
  ).toBeVisible();
  const permissions = page.getByRole("region", { name: "Default permissions" });
  await expect(
    permissions
      .locator("dl > div")
      .filter({ hasText: "Edit masks" })
      .getByRole("definition"),
  ).toHaveText("Blocked");
});

test("an expired session during a feature change returns to sign-in without confirming the change", async ({
  app,
  page,
}) => {
  app.data.managed_accounts = ["shared"];
  await page.route("**/api/workspace/features/shared", (route) =>
    route.fulfill({ status: 401, json: error("Expired") }),
  );
  await page.route("https://router.invalid/", (route) =>
    route.fulfill({ contentType: "text/html", body: "<h1>Sign in again</h1>" }),
  );
  await app.open(base + "/codex-shared/edit");
  await choose(page.getByRole("combobox", { name: "Streaming" }), "block");
  await app.button("Save features").click();
  await expect(page).toHaveURL("https://router.invalid/");
  await expect(page.getByText("Feature settings saved.")).toHaveCount(0);
});

test("a TypeSafe connection shows its decision endpoint instead of model feature switches", async ({
  app,
  page,
}) => {
  app.data.providers.decider = decisionProvider;
  await app.open(base + "/provider-decider");
  await expect(
    page.getByRole("heading", { name: "Decision API" }),
  ).toBeVisible();
  await expect(page.getByText("POST /v1/systemone")).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Default permissions" }),
  ).toHaveCount(0);
});
