const { test, expect } = require("./screen.cjs");
const { models, saved } = require("./catalog-data.ts");
const { error } = require("./app-data.ts");
const {
  configureAlias,
  aliasReport,
  primary,
  secondary,
} = require("./alias-data.ts");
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

test("a single direct target offers the default search provider without failover settings", async ({
  page,
  app,
}) => {
  const facts = await policy(
    { page, app },
    { strategy: "direct", targets: [secondary] },
  );
  await expect(
    facts.and(page.getByText("Gateway default", { exact: true })),
  ).toBeVisible();
  await expect(
    page.getByRole("term").filter({ hasText: "Failover" }),
  ).toHaveCount(0);
  await expect(page.getByText("personal/astra", { exact: true })).toBeVisible();
});

test("nested targets can filter the child catalog and retain links when the alias is disabled", async ({
  page,
  app,
}) => {
  app.data.aliases.child = { targets: [secondary], enabled: false };
  app.data.aliases.other = { targets: [{ ...primary, weight: 1 }] };
  await edit(
    { app, page },
    { strategy: "direct", targets: [{ alias: "child" }] },
  );
  const target = combo(page, "Target account or alias");
  const filter = combo(page, "Target model filter");
  await expect(page.getByRole("link", { name: "View child" })).toHaveAttribute(
    "href",
    /aliases\/child$/,
  );
  await expect(page.getByText(/· Disabled/)).toBeVisible();
  await choose(filter, "astra");
  await expect(filter).toHaveValue("astra");
  await choose(filter, "");
  await expect(filter).toHaveValue("Use alias selection");
  await choose(target, "alias:other");
  await expect(page.getByText(/· Direct/)).toBeVisible();
  await choose(target, "account:main");
  await expect(combo(page, "Target model")).toHaveValue("Choose a model");
  await expect(page.getByRole("link", { name: "View other" })).toHaveCount(0);
});

test("stale accounts and hidden models stay visible while a replacement is selected", async ({
  page,
  app,
}) => {
  const catalog = models();
  catalog[1].models = {};
  catalog[1].error = "Unavailable";
  await edit(
    { app, page },
    {
      strategy: "round_robin",
      targets: [
        { connection: "missing", model: "old" },
        { connection: "main", model: "archived" },
      ],
    },
    catalog,
  );
  await expect(combo(page, "Target 1 account or alias")).toHaveValue(
    "missing · Unavailable",
  );
  await expect(combo(page, "Target 2 model")).toHaveValue(
    "archived · Unavailable",
  );
  await expect(
    page.getByText("This model is unavailable", { exact: false }),
  ).toHaveCount(2);
  await choose(combo(page, "Target 1 account or alias"), "account:personal");
  await expect(combo(page, "Target 1 model")).toHaveValue("No enabled models");
  await expect(
    page.getByText("This account’s catalog could not load.", { exact: false }),
  ).toBeVisible();
  await choose(combo(page, "Target 2 model"), "vendor/chat");
  await expect(
    page.getByText("This model is unavailable", { exact: false }),
  ).toHaveCount(0);
});

test("field checks reject containers and preserve an explicit false when submission fails", async ({
  page,
  app,
}) => {
  await edit(
    { app, page },
    { checks: [{ path: "/accepted", operator: "equals" }] },
  );
  const payloads = [];
  await page.route("**/api/workspace/aliases/route", (route) => {
    payloads.push(route.request().postDataJSON());
    return route.fulfill({ status: 409, json: error("Updated elsewhere") });
  });
  await app.button("Responses").click();
  const literal = page.getByLabel("Value as JSON");
  await literal.fill('{"accepted":false}');
  await app.button("Save alias").click();
  await expect(
    page.getByText("Use a short JSON string,", { exact: false }),
  ).toBeVisible();
  expect(payloads).toHaveLength(0);
  await literal.fill("false");
  await app.button("Save alias").click();
  await expect(app.error("Updated elsewhere")).toBeVisible();
  expect(payloads[0].alias.checks).toEqual([
    { path: "/accepted", operator: "equals", value: false },
  ]);
  await expect(literal).toHaveValue("false");
});

test("required search limits and evaluator credentials guide the user to the first invalid panel", async ({
  page,
  app,
}) => {
  app.data.searxng_configured = true;
  await edit({ app, page });
  await app.button("Responses").click();
  await choose(combo(page, "Search provider"), "searxng");
  await choose(combo(page, "Search query"), "custom");
  await page
    .getByRole("checkbox", { name: /Require a completed web search/ })
    .check();
  await app.button("Limits").click();
  const limit = page.getByLabel("Web searches", { exact: true });
  await limit.fill("0");
  await app.button("Responses").click();
  await app.button("Save alias").click();
  await expect(limit).toBeFocused();
  await limit.clear();
  await app.button("Responses").click();
  const review = page.getByRole("checkbox", { name: /Review each answer/ });
  await review.check();
  const save = app.button("Save alias");
  await save.click();
  await expect(
    page.getByText("Choose an evaluator provider account."),
  ).toBeVisible();
  await choose(combo(page, "Evaluator provider account"), "main");
  await save.click();
  await expect(
    page.getByText("Choose an available evaluator model."),
  ).toBeVisible();
  await choose(combo(page, "Evaluator model"), "vendor/chat");
  await save.click();
  const criteria = page.getByLabel("Acceptance criteria");
  await expect(criteria).toBeFocused();
  await criteria.fill("Keep each quote short.");
  await review.uncheck();
  await expect(criteria).toHaveCount(0);
});

test("alias caching shows account restrictions and releases saved connections when requested", async ({
  app,
  page,
}) => {
  const { config, secondaryId } = require("./cache-data.ts");
  const settings = config({ account: { response: "off" } });
  await page.route("**/api/workspace/caching", (route) =>
    route.fulfill({ json: settings }),
  );
  await edit(
    { app, page },
    {
      cache: {
        response: { policy: "on", connection_id: secondaryId },
        prompt: { allow_explicit_writes: false },
      },
    },
  );
  await app.button("Caching").click();
  await expect(
    page.getByText(
      "Disabled by account. The saved override takes effect when allowed.",
    ),
  ).toBeVisible();
  const writes = combo(page, "Paid prompt cache writes");
  await expect(writes).toHaveValue("Block");
  await choose(writes, "allow");
  await expect(writes).toHaveValue("Allow");
  await choose(writes, "inherit");
  await expect(writes).toHaveValue("Default");
  await choose(combo(page, "Reuse mode"), "deduplicate");
  const release = page.getByText(/release this saved reference/);
  await expect(release).toBeVisible();
  const connection = combo(page, "Cache connection");
  await expect(connection).toHaveValue("Docs");
  await choose(connection, "inherit");
  await expect(release).toHaveCount(0);
  await expect(connection).toHaveCount(0);
  await expect(page.getByText(/Disabled by account/)).toBeVisible();
});

test("a custom score explains the active priorities and zero-weight metrics", async ({
  app,
  page,
}) => {
  const facts = await policy(
    { app, page },
    {
      strategy: "custom",
      weights: {
        quality: 50,
        latency: 0,
        cost: 30,
        reliability: 20,
        throughput: 0,
      },
    },
  );
  const weights = facts.filter({ hasText: "quality 50%" });
  for (const metric of [
    "latency 0%",
    "cost 30%",
    "reliability 20%",
    "throughput 0%",
  ]) {
    await expect(weights).toContainText(metric);
  }
});

test("a removed fallback is explicit until replaced, and can be cleared to require measured models", async ({
  page,
  app,
}) => {
  await edit({ app, page }, { strategy: "fastest", fallback_model: "retired" });
  const fallback = combo(page, "Fallback when no model has measurements");
  await expect(fallback).toHaveValue("retired · Unavailable");
  const attempts = [];
  await page.route("**/api/workspace/aliases/route", (route) => {
    attempts.push(route.request().postDataJSON().alias);
    return route.fulfill({ status: 409, json: error("Routing changed") });
  });
  await app.button("Save alias").click();
  await expect(
    page.getByText("Choose an available fallback model or clear the fallback."),
  ).toBeVisible();
  expect(attempts).toHaveLength(0);
  await choose(fallback, "astra");
  await expect(fallback).toHaveValue("astra");
  await choose(combo(page, "Failover policy"), "off");
  await expect(combo(page, "Maximum provider attempts")).toHaveCount(0);
  await app.button("Save alias").click();
  await expect(app.error("Routing changed")).toBeVisible();
  expect(attempts[0]).toMatchObject({
    fallback_model: "astra",
    failover_enabled: false,
  });
  await choose(fallback, "");
  await expect(fallback).toHaveValue("None · require 24h measurements");
  await choose(combo(page, "Failover policy"), "automatic");
  await app.button("Save alias").click();
  await expect.poll(() => attempts.length).toBe(2);
  expect(attempts[1]).toMatchObject({
    fallback_model: null,
    failover_enabled: true,
  });
});

test("answer retries only include selected validation failures", async ({
  page,
  app,
}) => {
  await edit(
    { app, page },
    {
      validate_output: true,
      max_attempts: 2,
      escalate_on: ["empty_output", "incomplete_output"],
    },
  );
  await app.button("Responses").click();
  const empty = page.getByRole("checkbox", { name: "Empty answer" });
  const schema = page.getByRole("checkbox", { name: "Schema mismatch" });
  await empty.uncheck();
  await schema.check();
  await app.button("Routing").click();
  await app.button("Responses").click();
  await expect(empty).not.toBeChecked();
  await expect(schema).toBeChecked();
  await page.route("**/api/workspace/aliases/route", (route) =>
    route.fulfill({ status: 409, json: error("New revision") }),
  );
  const pending = page.waitForRequest("**/api/workspace/aliases/route");
  await app.button("Save alias").click();
  await expect(app.error("New revision")).toBeVisible();
  expect((await pending).postDataJSON().alias).toMatchObject({
    max_attempts: 2,
    escalate_on: ["incomplete_output", "schema_mismatch"],
  });
});

async function inspect({ app, page }) {
  configureAlias(app.data);
  const report = aliasReport(
    "route",
    app.data.aliases.route,
    "astra",
    Math.floor(Date.now() / 1000),
  );
  await page.route("**/api/workspace/aliases/route/report*", (route) =>
    route.fulfill({ json: report }),
  );
  await app.open("/aliases/route");
  return report;
}

test("restoring a policy uses the current workspace revision and allows a retry after a conflict", async ({
  page,
  app,
}) => {
  const report = await inspect({ app, page });
  const revisions = [];
  await page.route("**/api/workspace/aliases/route", (route) => {
    const data = route.request().postDataJSON();
    revisions.push(data);
    if (revisions.length === 1)
      return route.fulfill({
        status: 409,
        json: error("Policy update in progress"),
      });
    app.data.aliases.route = data.alias;
    return route.fulfill({ json: saved(++app.data.revision) });
  });
  await app.button("Versions").click();
  await expect(app.button("Restore revision 4?")).toHaveCount(0);
  await app.button("Restore revision 3?").click();
  const confirm = page
    .getByRole("dialog")
    .getByRole("button", { name: "Restore" });
  await confirm.click();
  await expect(app.error("Policy update in progress")).toBeVisible();
  const expected = {
    revision: app.data.revision,
    alias: report.versions[1].alias,
  };
  expect(revisions).toEqual([expected]);
  await app.snapshot();
  await confirm.click();
  await expect(page.getByText("Alias version restored.")).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Request policy" }),
  ).toBeVisible();
  expect(revisions).toEqual([expected, expected]);
});

test("execution history can sort completed and interrupted routes by final model", async ({
  page,
  app,
}) => {
  const report = await inspect({ page, app });
  report.recent.push({
    ...report.recent[0],
    trace_id: "26".repeat(16),
    model: null,
    effort: null,
    tokens: null,
    accepted: null,
    outcome: "cancelled",
  });
  await app.button("Activity").click();
  const table = page.getByRole("table", { name: "executions" });
  const rows = table.getByRole("row");
  const header = table.getByRole("columnheader", { name: "Final model" });
  await expect(rows).toHaveCount(3);
  await header.getByRole("button").click();
  await expect(header).toHaveAttribute("aria-sort", "ascending");
  await expect(rows.nth(1)).toContainText("astra");
  await header.getByRole("button").click();
  await expect(rows.nth(1)).toContainText(/cancelled/i);
  await expect(rows.nth(1)).toContainText("—");
});

for (const search of [false, true]) {
  test(
    "the cache preview explains why " +
      (search ? "live search" : "a classifier") +
      " prevents response reuse",
    async ({ page, app }) => {
      const { config } = require("./cache-data.ts");
      await page.route("**/api/workspace/caching", (route) =>
        route.fulfill({ json: config() }),
      );
      await edit(
        { page, app },
        search
          ? { web_search: "enable" }
          : {
              strategy: "intent",
              decision: { connection: "main", model: "vendor/chat" },
            },
      );
      await app.button("Caching").click();
      await expect(
        page.getByText(
          search
            ? "Live search skips response reuse and provider prompt hints."
            : "Requests using a classifier or evaluator skip response reuse.",
        ),
      ).toBeVisible();
    },
  );
}
