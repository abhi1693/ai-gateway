const { test, expect } = require("./screen.cjs");
const {
  trace,
  detail,
  call,
  failover,
  historyPage,
  logChoices,
  accountToken,
} = require("./trace-data.ts");
const { error } = require("./app-data.ts");
const { configureAlias } = require("./alias-data.ts");

const path = "/logs/" + trace;
const logs = "**/api/workspace" + path;
const text = (page, value) => page.getByText(value, { exact: true });

test("a new earlier call on refresh keeps expanded details with their provider attempt", async ({
  app,
  page,
}) => {
  await page.clock.install();
  const answering = call({ target: "final-destination" });
  let response = detail({}, [answering]);
  await page.route(logs, (route) => route.fulfill({ json: response }));
  await app.open(path);
  await text(page, "Call details").click();
  await expect(text(page, "final-destination")).toBeVisible();
  const earlier = call({
    role: "classifier",
    start_ms: 5,
    target: "classification",
    success: true,
    duration_ms: 10,
  });
  response = detail({ outcome: "completed", sent: true }, [
    earlier,
    { ...answering, duration_ms: 20, success: true },
  ]);
  await page.clock.fastForward(5500);
  await expect(text(page, "Completed")).toBeVisible();
  await expect(text(page, "Call details")).toHaveCount(2);
  await expect(text(page, "classification")).toBeHidden();
  await expect(text(page, "final-destination")).toBeVisible();
});

const link = (page, name) => page.getByRole("link", { name, exact: true });
async function show({ app, page }, response, query = "") {
  await page.route(logs, (route) => route.fulfill({ json: response }));
  await app.open(path + query);
  await expect(
    page.getByRole("heading", { name: "Provider calls" }),
  ).toBeVisible();
}

test("reports without timestamps keep repeated attempts distinct", async ({
  app,
  page,
}) => {
  const first = call({
    start_ms: null,
    connection: null,
    dispatched: false,
    target: "unavailable-destination",
    failure: "open_circuit",
    circuit: "open",
    cooldown_seconds: 10,
  });
  const second = call({
    ...first,
    dispatched: true,
    success: false,
    status: 504,
    circuit: "half_open",
    cooldown_seconds: 0,
    failure: "timeout",
    slow: true,
    schema_valid: false,
  });
  await show(
    { app, page },
    detail(
      {
        outcome: "failed",
        connection: null,
        accepted: false,
        sent: false,
        streaming: false,
      },
      [first, second],
    ),
  );
  await expect(text(page, "Unknown provider account")).toHaveCount(2);
  await expect(text(page, "Circuit open · 10 s")).toBeVisible();
  await expect(text(page, "Circuit half open")).toBeVisible();
  await expect(text(page, "Slow call")).toBeVisible();
  await expect(
    page.getByRole("listitem").filter({ hasText: "Skipped" }),
  ).toBeVisible();
  await expect(text(page, "Buffered")).toBeVisible();
  await expect(text(page, "Incomplete")).toBeVisible();
  await expect(text(page, "Rejected")).toBeVisible();
  await text(page, "Call details").last().click();
  await expect(text(page, "unavailable-destination").first()).toBeHidden();
  await expect(text(page, "unavailable-destination").last()).toBeVisible();
});

test("an evaluation preserves scoped links, failures and delivery details when a fallback recovers", async ({
  app,
  page,
}) => {
  configureAlias(app.data);
  const policy = "c".repeat(32);
  const failure = call({
    role: "answer",
    connection: "main",
    target: "main/vendor/chat",
    model: "vendor/chat",
    start_ms: 12,
    duration_ms: 32,
    provider_status: 400,
    status: 502,
    validation: "bad_input",
    success: false,
    effort: "high",
    alias_path: ["route", "leaf"],
  });
  const recovered = call({
    start_ms: 48,
    success: true,
    duration_ms: 35,
    session_affinity: true,
    fallback: true,
    schema_valid: true,
    provider_status: 200,
    status: 200,
    generated_images: 1,
    estimated_usd: 0.004,
    model_id: "astra-chat",
    provider_id: "openai",
  });
  const payload = detail(
    {
      revision: 6,
      requested: "route",
      outcome: "completed",
      duration_ms: 86,
      evaluation: true,
      retries: 1,
      sent: true,
      accepted: true,
      queue_wait_ms: 12,
      provider_status: 200,
      status: 200,
      http_status: 200,
      variant: "control",
      request_id: "gateway-request",
      policy_id: policy,
      failover: failover({
        session_hit: false,
        primary_attempted: true,
        primary_failed: true,
        switches: 1,
        extra_ms: 48,
        extra_usd: 0.003,
        reasons: ["invalid_request"],
      }),
      provider_error: {
        code: "invalid_value",
        param: "temperature",
        request_id: "provider-request",
      },
      effort: "high",
      validation: "schema_valid",
      cache_status: "BYPASS",
      cache_reason: "test_mode",
    },
    [failure, recovered],
  );
  payload.phases = [{ name: "model_selection", start_ms: 0, duration_ms: 7 }];
  payload.reset_decisions = ["change_model", "no_session"];
  payload.task_rule = true;
  await show(
    { app, page },
    payload,
    "?mode=evaluation&view=calls&token_label=untrusted",
  );
  const prefix = app.workspaceRoot;
  await expect(link(page, "route")).toHaveAttribute(
    "href",
    prefix + "/aliases/route",
  );
  await expect(link(page, "Analyst token")).toHaveAttribute(
    "href",
    prefix + "/tokens/notebook",
  );
  const policyUrl = new URL(
    await link(page, policy).getAttribute("href"),
    page.url(),
  );
  expect(policyUrl.pathname).toBe(prefix + "/logs");
  expect(Object.fromEntries(policyUrl.searchParams)).toEqual({
    period: "30d",
    mode: "evaluation",
    policy_id: policy,
    view: "calls",
  });
  await expect(link(page, "Model specifications")).toHaveAttribute(
    "href",
    prefix + "/models/catalog/astra-chat",
  );
  await expect(link(page, "Provider")).toHaveAttribute(
    "href",
    prefix + "/providers/openai",
  );
  await expect(text(page, "Recovered")).toBeVisible();
  await expect(
    page.getByText(
      /Fallback used · Invalid request · 48 ms before switching · Failed attempt cost \$0\.003/,
    ),
  ).toBeVisible();
  for (const [name, id] of [
    ["Request ID", "gateway-request"],
    ["Provider request ID", "provider-request"],
  ]) {
    const group = page.getByRole("group", { name, exact: true });
    await expect(group).toContainText(id);
    await expect(
      group.getByRole("button", { name: "Copy " + name }),
    ).toBeVisible();
  }
  for (const value of [
    "Background job",
    "Worker response",
    "Saved",
    "invalid_value",
    "temperature",
    "BYPASS · Test mode",
    "Change model, No session",
    "Matched",
    "Session affinity",
    "1 image generated",
    "Gateway status 502",
    "Accepted",
    "Model selection",
  ])
    await expect(text(page, value)).toBeVisible();
  await text(page, "Call details").first().click();
  await expect(text(page, "route → leaf")).toBeVisible();
  await text(page, "View JSON").click();
  const metadata = page.getByRole("textbox", {
    name: "Trace metadata",
    exact: true,
  });
  await expect(metadata).not.toBeEditable();
  expect(JSON.parse(await metadata.inputValue())).toEqual(payload);
});

test("account traces use the owning workspace and retain only allowed filters", async ({
  app,
  page,
}) => {
  const policy = "abcd";
  const payload = detail(
    {
      outcome: "completed",
      policy_id: policy,
      failover: failover(),
      sent: true,
      streaming: true,
      cache_status: "MISS",
    },
    [
      call({
        provider_id: "openai",
        model_id: "astra-chat",
        generated_images: 2,
        success: true,
      }),
    ],
  );
  const requests = [];
  await page.route("**/api/account" + path + "**", (route) => {
    const req = route.request();
    requests.push([
      req.headers()["x-workspace-id"],
      Object.fromEntries(new URL(req.url()).searchParams),
    ]);
    return route.fulfill({ json: payload });
  });
  const owner = app.data.owner;
  await app.account(
    "logs/" + trace + "?workspace_id=" + owner + "&period=7d&raw=private",
  );
  await expect(text(page, "Kept on fallback")).toBeVisible();
  expect(requests).toEqual([[undefined, { workspace_id: owner }]]);
  await expect(link(page, "Studio")).toHaveAttribute(
    "href",
    app.root + "/w/" + owner + path,
  );
  await expect(link(page, "Analyst token")).toHaveAttribute(
    "href",
    app.root + "/w/" + owner + "/tokens/notebook",
  );
  await expect(link(page, "Model specifications")).toHaveAttribute(
    "href",
    app.root + "/models/astra-chat",
  );
  await expect(link(page, "Provider")).toHaveAttribute(
    "href",
    app.root + "/providers/openai",
  );
  await expect(link(page, "personal")).toHaveCount(0);
  for (const value of ["Streaming", "Sent", "2 images generated"])
    await expect(text(page, value)).toBeVisible();
  for (const [name, expected] of [
    ["Back to logs", { workspace_id: owner, period: "7d", mode: "live" }],
    [
      policy,
      { workspace_id: owner, period: "30d", mode: "live", policy_id: policy },
    ],
  ]) {
    const url = new URL(
      await link(page, name).getAttribute("href"),
      page.url(),
    );
    expect(url.pathname).toBe(app.root + "/logs");
    expect(Object.fromEntries(url.searchParams)).toEqual(expected);
  }
});

for (const [cache_status, label] of [
  ["HIT", "Cached response"],
  ["COALESCED", "Shared generation"],
]) {
  test(
    label + " reports zero new spend without creating a provider call",
    async ({ app, page }) => {
      const payload = detail({
        cache_status,
        outcome: "completed",
        sent: true,
        workspace_id: "f".repeat(32),
        connection: null,
      });
      await show({ app, page }, payload);
      await expect(
        text(page, label + " · No new provider call · $0.00"),
      ).toBeVisible();
      await expect(text(page, "No provider calls recorded.")).toBeVisible();
      await expect(text(page, "Request cost")).toHaveCount(0);
      await expect(
        text(page, "Timing data is unavailable for this execution."),
      ).toBeVisible();
      await expect(link(page, "Analyst token")).toHaveCount(0);
      await expect(text(page, "Analyst token")).toBeVisible();
    },
  );
}

for (const [status, message] of [
  [404, "This trace is unavailable"],
  [422, "The filters or page have expired."],
]) {
  test(
    "a trace error " +
      status +
      " offers a route back without displaying stale request data",
    async ({ app, page }) => {
      await page.route(logs, (route) =>
        route.fulfill({ status, json: error("Unavailable") }),
      );
      await app.open(path);
      await expect(
        page.getByRole("alert").filter({ hasText: message }),
      ).toBeVisible();
      await expect(link(page, "Back to logs")).toHaveAttribute(
        "href",
        /\/logs\?/,
      );
      await expect(text(page, "Request metadata")).toHaveCount(0);
    },
  );
}

test("invalid trace bookmarks stay local and never trigger a request", async ({
  app,
  page,
}) => {
  await app.open("/logs/invalid-id");
  await expect(
    page.getByRole("alert").filter({ hasText: "Invalid trace ID." }),
  ).toBeVisible();
  await expect(link(page, "Back to logs")).toHaveAttribute(
    "href",
    app.workspaceRoot + "/logs?period=24h&mode=live",
  );
});

test("a temporary refresh error leaves trace details visible and backs off before retrying", async ({
  app,
  page,
}) => {
  await page.clock.install();
  let reads = 0;
  await page.route(logs, (route) => {
    reads++;
    if (reads === 2)
      return route.fulfill({ status: 503, json: error("Try again") });
    return route.fulfill({
      json: detail(
        { outcome: reads === 1 ? "pending" : "completed", duration_ms: 1250 },
        [call({ effort: "low" })],
      ),
    });
  });
  await app.open(path);
  await expect(link(page, "personal/astra")).toHaveAttribute(
    "href",
    app.workspaceRoot + "/providers/connections/codex-personal",
  );
  await expect(text(page, "Pending")).toBeVisible();
  await page.clock.fastForward(5100);
  await expect(app.error("Could not refresh monitoring.")).toBeVisible();
  await expect(text(page, "Analyst token")).toBeVisible();
  await page.clock.fastForward(10000);
  expect(reads).toBe(2);
  await page.clock.fastForward(21000);
  await expect(text(page, "Completed")).toBeVisible();
  expect(reads).toBe(3);
});

test("a removed alias that shares an object property name stays plain text on its trace", async ({
  app,
  page,
}) => {
  const job = detail({
    requested: "constructor",
    outcome: "completed",
    connection: null,
  });
  await show({ app, page }, job);
  await expect(
    page.getByRole("heading", { name: "constructor", exact: true }),
  ).toBeVisible();
  await expect(link(page, "constructor")).toHaveCount(0);
});

test("request history separates cache hits from shared generations and keeps modified clicks out of the trace drawer", async ({
  app,
  page,
  context,
}) => {
  configureAlias(app.data);
  const current = detail({
    requested: "route",
    cache_status: "COALESCED",
    outcome: "completed",
    status: 200,
    streaming: true,
    queue_wait_ms: null,
    model: null,
  });
  const next = detail({
    trace_id: "f".repeat(32),
    cache_status: "HIT",
    outcome: "completed",
    status: 200,
    queue_wait_ms: null,
    retries: 2,
    streaming: false,
  });
  await page.route("**/api/workspace/logs?*", (route) =>
    route.fulfill({ json: historyPage(current, next) }),
  );
  await page.route("**/api/workspace/logs/choices?*", (route) =>
    route.fulfill({ json: logChoices }),
  );
  await page.route(logs, (route) => route.fulfill({ json: current }));
  await page.route("**/api/workspace/logs/" + next.job.trace_id, (route) =>
    route.fulfill({ json: next }),
  );
  await app.open("/logs?token_id=notebook");
  const first = page.getByRole("row").filter({ hasText: "Shared generation" });
  await expect(first).toContainText("Streaming");
  const other = page.getByRole("row").filter({ hasText: "Cached response" });
  await expect(other).toContainText("2 retries");
  const alias = first.getByRole("link", { name: "route", exact: true });
  const modal = page.getByRole("dialog", { name: "Request details" });
  const url = new URL(await alias.getAttribute("href"), page.url()).href;
  await context.route("**/*", app.serve);
  await context.route(logs, (route) => route.fulfill({ json: current }));
  const opening = context.waitForEvent("page");
  await alias.click({ modifiers: ["Shift"] });
  const tab = await opening;
  await tab.waitForURL(url);
  await expect(tab).toHaveURL(url);
  await expect(
    tab.getByRole("heading", { name: "route", exact: true }),
  ).toBeVisible();
  await tab.close();
  await expect(modal).toHaveCount(0);
  await alias.click();
  await expect(
    modal.getByRole("link", { name: "route", exact: true }),
  ).toHaveAttribute("href", app.workspaceRoot + "/aliases/route");
  await app.button("Next request").click();
  await expect(
    modal.getByRole("heading", { name: "personal/astra" }),
  ).toBeVisible();
  await expect(app.button("Next request")).toBeDisabled();
  await app.button("Previous request").click();
  await expect(
    modal.getByRole("heading", { name: "route", exact: true }),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(modal).not.toBeVisible();
});

test("account log filters list tokens only in scope and preserve unavailable model choices", async ({
  page,
  app,
}) => {
  const other = "f".repeat(32);
  app.identity.workspaces.push({
    ...app.identity.workspaces[0],
    id: other,
    name: "Research",
    is_default: false,
  });
  await page.route("**/api/account/tokens", (route) =>
    route.fulfill({
      json: [
        accountToken("Analyst", "notebook", app.data.owner),
        accountToken("Trainer", "other", other),
      ],
    }),
  );
  await page.route("**/api/account/logs?*", (route) => {
    const entry = detail(
      { model: "retired", accepted: false, queue_wait_ms: 4 },
      [call({ connection: null, success: null })],
    );
    return route.fulfill({ json: historyPage(entry) });
  });
  await page.route("**/api/account/logs/choices?*", (route) =>
    route.fulfill({ json: logChoices }),
  );
  await app.account(
    "logs?workspace_id=" + app.data.owner + "&model=retired&view=calls",
  );
  await expect(
    page.getByRole("combobox", { name: "Model", exact: true }),
  ).toHaveValue("retired (unavailable)");
  await expect(
    page.getByRole("row").filter({ hasText: "Unknown" }),
  ).toContainText("Studio");
  await page.getByText("More filters", { exact: true }).click();
  const token = page.getByRole("combobox", { name: "API token", exact: true });
  await token.click();
  await expect(
    page.getByRole("option", { name: "Analyst · Studio" }),
  ).toBeVisible();
  await expect(page.getByRole("option", { name: /Trainer/ })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await app.snapshot();
  await app.account("logs?model=retired");
  await page.getByText("More filters", { exact: true }).click();
  await token.click();
  await expect(
    page.getByRole("option", { name: "Trainer · Research" }),
  ).toBeVisible();
  await expect(
    page.getByRole("option", { name: "Analyst · Studio" }),
  ).toBeVisible();
});

test("a failed filter lookup leaves the requested model and log rows usable", async ({
  app,
  page,
}) => {
  await page.route("**/api/workspace/logs?*", (route) =>
    route.fulfill({ json: historyPage(detail()) }),
  );
  await page.route("**/api/workspace/logs/choices?*", (route) =>
    route.fulfill({ status: 503, json: error("Unavailable") }),
  );
  await app.open("/logs?model=astra");
  await expect(app.error(/Couldn’t load log filters/)).toBeVisible();
  await expect(
    page.getByRole("combobox", { name: "Model", exact: true }),
  ).toHaveValue("astra");
  await expect(link(page, "personal/astra")).toBeVisible();
});

for (const width of [390, 1440]) {
  test(`compact direct request keeps diagnostics accessible at ${width}px`, async ({
    app,
    page,
    context,
  }) => {
    await page.setViewportSize({ width, height: 900 });
    const payload = detail(
      {
        outcome: "completed",
        sent: true,
        streaming: true,
        request_id: "abcd1234abcd1234",
        duration_ms: 1290,
        status: 200,
        http_status: 200,
        tokens: 106,
        revision: 3,
        cache_status: "BYPASS",
        cache_reason: "disabled",
      },
      [
        call({
          start_ms: 875,
          duration_ms: 378,
          first_token_ms: 377,
          success: true,
          provider_status: 200,
          tokens: 106,
        }),
      ],
    );
    payload.first_output_ms = 1240;
    payload.phases = [
      ["discovery", 830, 0],
      ["admission", 852, 22],
      ["database_checkout", 853, 0],
      ["authorization_query", 853, 3],
      ["delivery", 1240, 50],
      ["settlement", 1250, 27],
    ].map(([name, start_ms, duration_ms]) => ({ name, start_ms, duration_ms }));
    await page.route(logs, (r) => r.fulfill({ json: payload }));
    await app.open(path + "?period=7d");
    const timeline = page.getByRole("table", { name: "Request timeline" });
    await expect(timeline).toBeVisible();
    expect(
      await text(page, trace).evaluate(
        (el) =>
          el.clientHeight <= parseFloat(getComputedStyle(el).lineHeight) + 1,
      ),
    ).toBe(true);
    if (process.env.TRACE_SHOTS)
      await page.screenshot({
        path: process.env.TRACE_SHOTS + "/" + width + ".png",
        fullPage: true,
      });
    await expect(
      page.getByRole("main").getByRole("link", { name: /^(Back to )?logs$/i }),
    ).toHaveCount(1);
    await expect(text(page, "Policy ID")).toHaveCount(0);
    await expect(text(page, "Known spend")).toBeVisible();
    await expect(
      timeline.getByRole("row").filter({ hasText: "Discovery" }),
    ).toContainText("0 ms");
    if (width > 1000)
      expect((await timeline.boundingBox()).height).toBeLessThan(300);
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await app.button("Copy Trace ID").click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
      trace,
    );
    await text(page, "View JSON").click();
    const json = page.getByRole("textbox", { name: "Trace metadata" });
    expect(JSON.parse(await json.inputValue())).toEqual(payload);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
  });
}
