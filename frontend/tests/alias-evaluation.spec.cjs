const { test, expect } = require("./screen.cjs");
const { configureAlias, targets, result } = require("./alias-data.ts");
const { token, error } = require("./app-data.ts");
const { choose } = require("./combobox.cjs");

const combo = (page, name) => page.getByRole("combobox", { name });
const baseline = "personal/astra";
const request = { messages: [{ role: "user", content: "Choose a city" }] };
const sample = { request, contains: ["Paris"] };
const evaluate = "**/api/workspace/aliases/route/evaluate";
const catalog = "**/api/workspace/playground/targets**";

async function openEvaluation({ app, page }, available = targets) {
  configureAlias(app.data, {
    strategy: "intent",
    decision: { connection: "main", model: "vendor/chat" },
  });
  app.data.tokens = [
    token(),
    token({
      id: "expired",
      name: "Expired",
      status: "expired",
      policy: { expires: 1 },
    }),
    token({
      id: "paused",
      name: "Paused",
      status: "paused",
      policy: { paused: true },
    }),
  ];
  await page.route(catalog, (route) => route.fulfill({ json: available }));
  await app.open("/aliases/route");
  await app.button("Evaluate").click();
  await choose(combo(page, "Evaluation token"), "notebook");
  return page.getByRole("textbox", { name: "Cases (JSON)" });
}

test("preflight refuses missing messages, oversize datasets and direct requests with alias limits", async ({
  app,
  page,
}) => {
  const input = await openEvaluation({ app, page });
  const check = app.button("Check requests");
  for (const dataset of [
    [],
    [{ request: {} }],
    [{ request: { messages: [] } }],
    [{ request: { ...request, model: "injected" } }],
    Array(51).fill(sample),
  ]) {
    await input.fill(JSON.stringify(dataset));
    await expect(
      page.getByText("Enter an array of cases", { exact: false }),
    ).toBeVisible();
    await expect(check).toBeDisabled();
  }
  await input.fill(JSON.stringify([{ request: { ...request, max_calls: 3 } }]));
  await expect(check).toBeEnabled();
  await choose(combo(page, "Direct baseline"), baseline);
  await expect(
    page.getByText("Direct baselines cannot enforce", { exact: false }),
  ).toBeVisible();
  await expect(check).toBeDisabled();
  await choose(combo(page, "Direct baseline"), "");
  await expect(check).toBeEnabled();
});

test("a comparison alternates targets and reports charges per accepted result without exporting prompts", async ({
  app,
  page,
}) => {
  const input = await openEvaluation({ app, page });
  const sent = [];
  await page.route(evaluate, (route) => {
    const trial = route.request().postDataJSON();
    sent.push(trial);
    const row =
      trial.target === "route"
        ? result({
            model: "vendor/chat",
            retries: 1,
            elapsed_ms: sent.length * 10,
            tokens: 12,
            usage_estimate_usd: 0.02,
            trace_id: "local",
          })
        : result({
            accepted: false,
            status: 422,
            model: "astra",
            variant: "personal",
            tokens: null,
          });
    return route.fulfill({ json: row });
  });
  await choose(combo(page, "Direct baseline"), baseline);
  await choose(combo(page, "Mode"), "live");
  const repeats = page.getByRole("spinbutton", { name: "Repeats" });
  const run = app.button("Run comparison");
  await input.fill(JSON.stringify(Array(26).fill(sample)));
  await repeats.fill("2");
  await expect(page.getByText("Limit this run to 100 requests.")).toBeVisible();
  await expect(run).toBeDisabled();
  await input.fill(
    JSON.stringify({
      cases: [{ ...sample, task_id: "place", task: "geography" }],
    }),
  );
  const consent = page.getByRole("checkbox", { name: /Send 4 requests/ });
  await expect(run).toBeDisabled();
  await consent.check();
  await run.click();
  await expect(
    page.getByRole("heading", { name: "Comparison", exact: true }),
  ).toBeVisible();
  await expect(consent).not.toBeChecked();
  await expect(run).toBeDisabled();
  expect(sent.map((t) => t.target)).toEqual([
    "route",
    baseline,
    baseline,
    "route",
  ]);
  expect(sent[0]).toMatchObject({
    token_id: "notebook",
    execute: true,
    revision: 7,
    request: { ...request, task_id: "place", routing_task: "geography" },
  });
  const summary = page.getByRole("row").filter({ hasText: "2 / 2" });
  await expect(summary).toContainText("40 ms");
  await expect(summary).toContainText("$0.02000000");
  await expect(
    page.getByRole("row").filter({ hasText: "0 / 2" }),
  ).toContainText("Unknown");
  const download = page.getByRole("link", { name: "Export results" });
  await expect(download).toHaveAttribute("download", "route-results.json");
  const json = decodeURIComponent(
    (await download.getAttribute("href")).split(",")[1],
  );
  expect(JSON.parse(json).map((row) => [row.example, row.repeat])).toEqual([
    [1, 1],
    [1, 1],
    [1, 2],
    [1, 2],
  ]);
  expect(json).not.toContain("Choose a city");
  expect(json).not.toContain("notebook");
});

test("a capacity rejection stops remaining cases and leaves the rejected result visible", async ({
  app,
  page,
}) => {
  const input = await openEvaluation({ app, page }, targets.slice(0, 1));
  await expect(combo(page, "Direct baseline")).toBeDisabled();
  let calls = 0;
  await page.route(evaluate, (route) => {
    calls++;
    return route.fulfill({
      json: result({
        accepted: false,
        executed: false,
        status: 429,
        error: "Quota reached",
      }),
    });
  });
  await input.fill(JSON.stringify([sample, sample]));
  await app.button("Check requests").click();
  await expect(app.error("Stopped after a permission")).toBeVisible();
  await expect(page.getByText("Quota reached", { exact: true })).toBeVisible();
  await expect(app.button("Check requests")).toBeEnabled();
  expect(calls).toBe(1);
});

test("stop aborts an in-flight request and subsequent preflights can recover from HTTP errors", async ({
  app,
  page,
}) => {
  await openEvaluation({ app, page });
  let unblock;
  const release = new Promise((resolve) => {
    unblock = resolve;
  });
  let calls = 0;
  await page.route(evaluate, async (route) => {
    if (++calls === 1) {
      await release;
      return route.abort();
    }
    if (calls === 2)
      return route.fulfill({ status: 500, json: error("Backend unavailable") });
    return route.fulfill({
      json: result({
        executed: false,
        preflight: { valid: true, eligible_candidates: 2 },
      }),
    });
  });
  const check = app.button("Check requests");
  await check.click();
  await expect.poll(() => calls).toBe(1);
  // A second submit event can arrive before the first fetch settles.
  await app.button("Stop").evaluate((button) => button.form.requestSubmit());
  await app.button("Stop").click();
  try {
    await expect(app.error("Stopped. In-flight")).toBeVisible();
  } finally {
    unblock();
  }
  await expect(check).toBeEnabled();
  expect(calls).toBe(1);
  await check.click();
  await expect(app.error("Trial failed")).toBeVisible();
  await check.click();
  await expect(page.getByText("Compatible", { exact: true })).toBeVisible();
  await page.getByText("Inspect", { exact: true }).click();
  await expect(page.getByText(/"eligible_candidates": 2/)).toBeVisible();
  expect(calls).toBe(3);
});
