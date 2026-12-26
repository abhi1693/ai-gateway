const { test, expect } = require("./screen.cjs");
const { models } = require("./catalog-data.ts");
const { configureAlias, primary, secondary } = require("./alias-data.ts");
const { choose } = require("./combobox.cjs");

const editor = "/aliases/route/edit";
const combo = (page, name) => page.getByRole("combobox", { name, exact: true });
const tasks = (page) =>
  page.getByRole("textbox", { name: "Exact task ID or routing task" });

async function edit({ page, app }, draft = {}, catalog = models()) {
  configureAlias(app.data, draft);
  await page.route("**/api/workspace/models", (route) =>
    route.fulfill({ json: catalog }),
  );
  await app.open(editor);
  await expect(app.button("Save alias")).toBeEnabled();
}

test("deleting a preceding target keeps focus and edits on the remaining provider", async ({
  app,
  page,
}) => {
  await edit({ app, page });
  const weights = page.getByRole("spinbutton", { name: "Weight" });
  await weights.nth(1).fill("9");
  await expect(page.getByText("75%", { exact: true })).toBeVisible();
  // Activate without stealing input focus, as an assistive command can do.
  await app.button("Remove Target 1").evaluate((button) => button.click());
  await expect(weights).toHaveValue("9");
  await expect(weights).toBeFocused();
  await expect(combo(page, "Target 1 account or alias")).toHaveValue(
    "personal",
  );
  await expect(page.getByText("100%", { exact: true })).toBeVisible();
  await app.button("Save alias").click();
  await expect(app.button("Add target")).toBeFocused();
});

test("editing task rules preserves the active field and its order as other rules are removed", async ({
  app,
  page,
}) => {
  await edit(
    { app, page },
    { task_rules: { draft: ["astra"], review: ["vendor/chat", "astra"] } },
  );
  await app.button("Task rules").click();
  const fields = tasks(page);
  await fields.nth(1).fill("answer");
  await app
    .button("Remove task rule")
    .first()
    .evaluate((button) => button.click());
  await expect(fields).toHaveValue("answer");
  await expect(fields).toBeFocused();
  await fields.pressSequentially("-in-steps");
  await expect(fields).toHaveValue("answer-in-steps");
  await app.button("Move astra up").click();
  await expect(page.getByText("1. astra", { exact: true })).toBeVisible();
  await app.button("Remove vendor/chat").click();
  await choose(combo(page, "Add model in priority order"), "vendor/chat");
  await expect(page.getByText("2. vendor/chat", { exact: true })).toBeVisible();
});

test("reordering and disabling targets recalculates traffic and keeps efforts with their model", async ({
  app,
  page,
}) => {
  await edit(
    { app, page },
    { targets: [{ ...primary, reasoning_effort: "high" }, secondary] },
  );
  const target = (i) =>
    page.getByRole("group", { name: "Target " + i, exact: true });
  await app.button("Move Target 2 up").click();
  await expect(combo(target(2), "Reasoning effort")).toHaveValue("high");
  await target(1).getByRole("checkbox", { name: "Enabled" }).uncheck();
  await expect(target(1)).toContainText("0%");
  await expect(target(2)).toContainText("100%");
  await target(2).locator("[draggable=true]").dragTo(target(1));
  await expect(combo(target(1), "Reasoning effort")).toHaveValue("high");
  await app.button("Responses").click();
  await expect(
    page.getByText("Reasoning effort is set on individual targets in Routing."),
  ).toBeVisible();
  await app.button("Routing").click();
  await choose(combo(target(1), "Reasoning effort"), "");
  await app.button("Responses").click();
  await choose(combo(page, "Effort for all targets"), "medium");
  await app.button("Routing").click();
  await expect(combo(target(1), "Reasoning effort")).toHaveCount(0);
});

async function policy({ page, app }, draft) {
  app.data.searxng_configured = true;
  configureAlias(app.data, draft);
  await app.open("/aliases/route");
  await expect(
    page.getByRole("heading", { name: "Request policy" }),
  ).toBeVisible();
  return page.getByRole("definition");
}

test("a private policy shows request limits, validation and task overrides without allowing trials", async ({
  app,
  page,
}) => {
  const facts = await policy(
    { app, page },
    {
      strategy: "intent",
      published: false,
      description: "Classify new requests",
      decision: { connection: "main", model: "paid" },
      decision_cache_seconds: 10,
      routine_tiebreak: "astra",
      prefer_subscriptions: true,
      allow_reasoning: false,
      streaming: false,
      evaluator: {
        connection: "main",
        model: "vendor/chat",
        criteria: "Cite evidence.",
      },
      output_schema: { type: "object" },
      send_schema: true,
      structured_output: "require",
      checks: [{ operator: "exists", path: "/city" }],
      validate_output: true,
      max_attempts: 3,
      web_search: "enable",
      search_provider: "searxng",
      require_search_query: true,
      require_search: true,
      deadline_ms: 5000,
      max_calls: 4,
      max_output_tokens: 600,
      max_total_tokens: 5000,
      max_tokens_per_call: 1000,
      max_searches: 2,
      max_web_operations: 3,
      quota_reserve_pct: 15,
      strict_limits: true,
      concurrency: 4,
      task_rules: { draft: ["astra", "vendor/chat"] },
    },
  );
  await expect(app.button("Evaluate")).toHaveCount(0);
  await expect(
    page.getByText("Only other aliases can call this alias."),
  ).toBeVisible();
  await expect(page.getByText("Classify new requests")).toBeVisible();
  for (const text of [
    "main/paid",
    "10 seconds",
    "Always on",
    "SearXNG",
    "Separate query required",
    "Preferred",
    "Required",
    "astra → vendor/chat",
  ]) {
    await expect(facts.and(page.getByText(text, { exact: true }))).toHaveCount(
      1,
    );
  }
  const checks = facts.filter({ hasText: "Generate with saved schema" });
  await expect(checks).toContainText("Evaluator · vendor/chat");
  await expect(checks).toContainText("Up to 3 attempts");
  await expect(facts.filter({ hasText: "5000 ms" })).toContainText(
    "4 in flight · Strict limits",
  );
});

test("primary-only failover displays a disabled backup and keeps zero limits explicit", async ({
  app,
  page,
}) => {
  const facts = await policy(
    { app, page },
    {
      strategy: "failover",
      targets: [
        { ...primary, weight: 1 },
        { ...secondary, enabled: false },
      ],
      require_primary: true,
      max_searches: 0,
      max_web_operations: 0,
      web_search: "deny",
      structured_output: "deny",
      reasoning_effort: "high",
    },
  );
  await expect(
    page.getByText("The primary is required.", { exact: false }),
  ).toBeVisible();
  await expect(
    facts.filter({ hasText: "0 searches · 0 web operations" }),
  ).toHaveCount(1);
  await expect(
    page.getByRole("term").filter({ hasText: "Session affinity" }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("listitem").filter({ hasText: "Fallback 1" }),
  ).toContainText("Disabled");
  await expect(facts.filter({ hasText: "high" })).toHaveCount(1);
});

test("weighted fallback shares exclude the primary and disabled child aliases can be inspected", async ({
  app,
  page,
}) => {
  app.data.aliases.child = {
    strategy: "direct",
    targets: [secondary],
    enabled: false,
  };
  app.data.aliases.parent = {
    strategy: "direct",
    targets: [{ alias: "route" }],
  };
  const facts = await policy(
    { app, page },
    {
      strategy: "failover",
      targets: [
        { ...primary, weight: 1 },
        { connection: "main", model: "paid", weight: 3 },
        { alias: "child", weight: 1 },
      ],
      weighted_fallbacks: true,
      session_affinity: false,
      failover_attempts: 1,
      search_provider: "provider",
    },
  );
  await expect(
    page.getByText("Distribute fallback requests by weight.", { exact: false }),
  ).toBeVisible();
  await expect(facts.filter({ hasText: "Custom · 1 attempt" })).toHaveCount(1);
  await expect(facts.filter({ hasText: "Provider only" })).toHaveCount(1);
  await expect(
    page.getByRole("listitem").filter({ hasText: "main/paid" }),
  ).toContainText("75%");
  await expect(
    page.getByRole("listitem").filter({ hasText: "child" }),
  ).toContainText("Alias disabled");
  await expect(
    page.getByRole("link", { name: "parent", exact: true }),
  ).toHaveAttribute("href", /aliases\/parent$/);
});

test("disabled scoring policy explains fallback and removes the evaluation action", async ({
  app,
  page,
}) => {
  const facts = await policy(
    { app, page },
    {
      strategy: "fastest",
      enabled: false,
      targets: [{ connection: "main", catalog: true }],
      fallback_model: "paid",
      max_latency_ms: 2345,
      search_provider: "searxng",
    },
  );
  await expect(
    page.getByText("This alias is unavailable for requests."),
  ).toBeVisible();
  await expect(app.button("Evaluate")).toHaveCount(0);
  await expect(
    facts.filter({ hasText: "Latest message by default" }),
  ).toHaveCount(1);
  await expect(facts.filter({ hasText: "2345" })).toHaveCount(1);
  await expect(facts.filter({ hasText: "paid" })).toHaveCount(1);
  await expect(page.getByText("main/*", { exact: true })).toBeVisible();
});

test("task classification flags unavailable model choices and accepts an updated rule", async ({
  app,
  page,
}) => {
  await edit(
    { app, page },
    {
      strategy: "intent",
      decision: { connection: "main", model: "archived" },
      routine_tiebreak: "retired",
    },
  );
  await app.button("Save alias").click();
  await expect(page.locator("form").getByRole("alert")).toContainText(
    "available decision model",
  );
  await choose(combo(page, "Decision provider account"), "personal");
  await choose(combo(page, "Decision model"), "astra");
  await app.button("Save alias").click();
  await expect(page.locator("form").getByRole("alert")).toContainText(
    "standard tie order",
  );
  const preference = combo(page, "Preferred model for tied routine tasks");
  await choose(preference, "astra");
  await choose(preference, "");
  const cache = page.getByRole("spinbutton", {
    name: "Cache decisions (seconds)",
  });
  await cache.fill("180");
  await cache.clear();
  await expect(cache).toHaveValue("");
  await page.getByRole("checkbox", { name: /Require a task ID/ }).check();
  await expect(page.locator("form").getByRole("alert")).toHaveCount(0);
});

test("removing a preceding field check preserves the remaining JSON literal and validation points to its new position", async ({
  app,
  page,
}) => {
  await edit({ app, page });
  await app.button("Responses").click();
  await app.button("Add field check").click();
  await page.getByLabel("Output pointer", { exact: true }).fill("/status");
  await choose(combo(page, "Check"), "equals_field");
  await page.getByLabel("Other output pointer").fill("/expected");
  await choose(combo(page, "Check"), "matches_input");
  await page.getByLabel("Input pointer").fill("/input");
  await app.button("Add field check").click();
  await page.getByLabel("Output pointer", { exact: true }).last().fill("/tags");
  await choose(combo(page, "Check").last(), "contains");
  const literal = page.getByLabel("Value as JSON");
  await literal.fill('"unfinished');
  await app.button("Remove check").first().click();
  await expect(literal).toHaveValue('"unfinished');
  await app.button("Routing").click();
  await app.button("Save alias").click();
  await expect(literal).toBeFocused();
  await expect(page.locator("form").getByRole("alert")).toContainText(
    "double quotes",
  );
  await literal.fill('"valid"');
  await app.button("Add schema").click();
  await page.getByLabel("Output schema").fill('{"type":"object"}');
  await page.getByRole("checkbox", { name: /Send schema/ }).check();
  await choose(combo(page, "Structured output"), "deny");
  await app.button("Save alias").click();
  await expect(page.locator("form").getByRole("alert")).toContainText(
    "remove the JSON checks",
  );
  await app.button("Remove schema").click();
  await app.button("Remove check").click();
  await expect(app.button("Add field check")).toHaveCount(0);
});
