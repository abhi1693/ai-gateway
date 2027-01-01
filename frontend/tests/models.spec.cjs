const { test, expect } = require("./screen.cjs");
const {
  models,
  saved,
  publicListing,
  publishedPrices,
} = require("./catalog-data.ts");
const { choose } = require("./combobox.cjs");
const { oauthAccount, error } = require("./app-data.ts");

const chat = "vendor/chat";
const list = "/models?view=workspace";
const rule = "**/api/workspace/providers/main/models";
const metadata = "**/api/workspace/providers/main/metadata";
const collection = "**/api/workspace/models";

function detail(model = chat, name = "main") {
  return (
    "/models/" +
    Buffer.from(JSON.stringify([name, model])).toString("base64url")
  );
}

function setup(app, page, overrides = {}) {
  app.data.providers.main = oauthAccount("openai");
  return page.route(collection, (route) =>
    route.fulfill({ json: models(overrides) }),
  );
}

const combo = (page, name) => page.getByRole("combobox", { name, exact: true });
const toast = (page, text) =>
  page.locator("[data-sonner-toast]").filter({ hasText: text });

test("provider specifications keep lifecycle notices visible on a narrow workspace screen", async ({
  page,
  app,
}) => {
  await page.setViewportSize({ width: 360, height: 800 });
  app.data.providers.main = oauthAccount("openai");
  const data = models();
  Object.assign(data[0].insights[chat], {
    catalog: publicListing,
    public_prices: publishedPrices,
    // A tab can still hold the previous workspace response during a rollout.
    endpoints: { previous: { latency_p50: 1 } },
    windows: { "24h": { first_ms: 410, requests: 2 } },
  });
  await page.route(collection, (route) => route.fulfill({ json: data }));
  await app.open(detail());
  await expect(page.getByText("dialog-next", { exact: true })).toBeVisible();
  await expect(page.getByText(/Scheduled shutdown.*2031/)).toBeVisible();
  const toggle = page.getByText("Provider specifications", { exact: true });
  const parameters = page.getByText("temperature, max_completion_tokens");
  await expect(parameters).not.toBeVisible();
  await toggle.press("Enter");
  await expect(parameters).toBeVisible();
  await expect(page.getByText("low, high", { exact: true })).toBeVisible();
  await page.getByText("Public rates · AI Model Catalog").click();
  await expect(page.getByText(/0\.19 .*1M tokens/)).toBeVisible();
  await expect(page.getByText(/OpenRouter endpoint comparisons/)).toHaveCount(
    0,
  );
  await expect(page.getByText("410 ms", { exact: true })).toBeVisible();
  await expect(page.getByText(/0\.08 .*1M tokens/)).toContainText("Tier batch");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    360,
  );
});

test("model access requires a connected provider", async ({ page, app }) => {
  app.data.subscriptions = [];
  await app.open("/models/add");
  await expect(
    page.getByRole("heading", { name: "No providers" }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Connect a provider", exact: true }),
  ).toHaveAttribute("href", /providers\/connections\/add$/);
  await expect(app.button("Save rule")).toHaveCount(0);
});

test("new access rules scope discovery and save to the chosen provider", async ({
  page,
  app,
}) => {
  await setup(app, page);
  app.data.rules.personal = { astra: true };
  const writes = [];
  await page.route(rule, (route) => {
    writes.push(route.request().postDataJSON());
    app.data.rules.main = { [chat]: true };
    return route.fulfill({ json: saved(8) });
  });
  await app.open("/models/add");
  await choose(combo(page, "Provider"), "personal");
  await expect(app.button("Save rule")).toBeDisabled();
  await choose(combo(page, "Provider"), "main");
  await choose(combo(page, "Model"), chat);
  await choose(combo(page, "Access"), "enabled");
  await app.button("Save rule").click();
  await expect(page).toHaveURL(new RegExp(detail() + "$"));
  await expect(page.getByText("Workspace rule", { exact: true })).toBeVisible();
  expect(writes).toEqual([{ model: chat, enabled: true }]);
});

test("rejected rule edits keep the current selection for retry", async ({
  page,
  app,
}) => {
  await setup(app, page);
  app.data.rules.main = { [chat]: true };
  const writes = [];
  await page.route(rule, (route) => {
    writes.push(route.request().postDataJSON());
    if (writes.length === 1)
      return route.fulfill({
        status: 403,
        json: error("Insufficient workspace access"),
      });
    app.data.rules.main[chat] = false;
    return route.fulfill({ json: saved(8) });
  });
  await app.open(detail() + "/edit");
  await choose(combo(page, "Access"), "disabled");
  await app.button("Save rule").click();
  await expect(app.error("Insufficient workspace access")).toBeVisible();
  await expect(combo(page, "Access")).toHaveValue("Disabled");
  await app.snapshot();
  await app.button("Save rule").click();
  await expect(page).toHaveURL(new RegExp(detail() + "$"));
  await expect(
    page.getByText("Disabled", { exact: true }).first(),
  ).toBeVisible();
  expect(writes).toEqual(Array(2).fill({ model: chat, enabled: false }));
});

test("deleting an explicit rule restores the default and returns to workspace models", async ({
  page,
  app,
}) => {
  await setup(app, page);
  app.data.rules.main = { [chat]: false };
  const removed = [];
  await page.route(rule + "?*", (route) => {
    const request = route.request();
    removed.push([
      request.method(),
      new URL(request.url()).searchParams.get("model"),
    ]);
    delete app.data.rules.main[chat];
    return route.fulfill({ json: saved(8) });
  });
  await app.open(detail());
  await app.button("Delete the rule for " + chat + "?").click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Delete rule" })
    .click();
  await expect(page).toHaveURL(/\/models\?view=workspace$/);
  await expect(page.getByRole("row").filter({ hasText: chat })).toContainText(
    "Enabled",
  );
  expect(removed).toEqual([["DELETE", chat]]);
});

test("metadata saves preserve free pricing, rates and the workspace revision", async ({
  page,
  app,
}) => {
  await setup(app, page);
  const writes = [];
  await page.route(metadata, (route) => {
    writes.push(route.request().postDataJSON());
    return route.fulfill({ json: saved(8) });
  });
  await app.open(detail() + "/edit");
  await page.getByLabel("Context tokens").fill("50000");
  await page.getByLabel("Input / 1M").fill("0");
  await app.button("Add rate").click();
  await choose(combo(page, "Usage"), "image");
  await choose(combo(page, "Direction"), "output");
  await choose(combo(page, "Per"), "image");
  await page.getByLabel("USD", { exact: true }).fill("0.15");
  await page.getByLabel("Service tier").fill("priority");
  await app.button("Save metadata").click();
  await expect(toast(page, "Metadata overrides added.")).toBeVisible();
  expect(writes).toEqual([
    {
      model: chat,
      revision: app.data.revision,
      values: {
        context: 50000,
        input_usd: 0,
        rates: [
          {
            medium: "image",
            direction: "output",
            unit: "image",
            tier: "priority",
            usd: 0.15,
          },
        ],
      },
    },
  ]);
});

test("a stale metadata edit is recoverable, and empty fields clear overrides", async ({
  page,
  app,
}) => {
  await setup(app, page, { output: 500 });
  const writes = [];
  await page.route(metadata, (route) => {
    writes.push(route.request().postDataJSON());
    return writes.length === 1
      ? route.fulfill({ status: 409, json: error("Workspace changed") })
      : route.fulfill({ json: saved(8) });
  });
  await app.open(detail() + "/edit");
  const output = page.getByLabel("Max output tokens");
  await expect(output).toHaveValue("500");
  await output.fill("800");
  await app.button("Save metadata").click();
  await expect(app.error("Workspace changed")).toBeVisible();
  await expect(output).toHaveValue("800");
  await output.fill("");
  await app.button("Save metadata").click();
  await expect(toast(page, "Metadata overrides cleared.")).toBeVisible();
  expect(writes.map((write) => write.values)).toEqual([{ output: 800 }, {}]);
});

test("subscriptions permit token limits without API pricing fields", async ({
  page,
  app,
}) => {
  await setup(app, page);
  await app.open(detail("astra", "personal") + "/edit");
  await expect(page.getByLabel("Max output tokens")).toBeVisible();
  await expect(page.getByLabel("Input / 1M")).toHaveCount(0);
  await expect(app.button("Add rate")).toHaveCount(0);
});

test("pricing summaries distinguish per-request charges, tiers and subscriptions", async ({
  page,
  app,
}) => {
  await setup(app, page);
  await app.open(list);
  await expect(page.getByText("$0.05 / request")).toBeVisible();
  await expect(page.getByText("Tiered", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("row").filter({ hasText: "astra" }),
  ).toContainText("Subscription");
  await expect(page.getByText("archived")).toHaveCount(0);
  await app.snapshot();
  await app.open(detail("image"));
  await expect(page.getByRole("link", { name: "Create image" })).toBeVisible();
});

test("an offline provider keeps access rules editable and reports stale discovery", async ({
  page,
  app,
}) => {
  app.data.providers.main = oauthAccount("openai");
  app.data.rules.main = { archived: true };
  await page.route(collection, (route) =>
    route.fulfill({ json: [{ ...models()[0], error: "catalog unavailable" }] }),
  );
  await app.open(detail("archived"));
  await expect(page.getByText(/Showing the last saved catalog/)).toBeVisible();
  await expect(page.getByText(/Outside current catalog/)).toBeVisible();
  await expect(page.getByRole("link", { name: "Open Playground" })).toHaveCount(
    0,
  );
  await app.snapshot();
  await page.route(collection, (route) => route.fulfill({ status: 500 }));
  await app.open(detail("archived") + "/edit");
  await expect(app.error("Catalog refresh failed")).toBeVisible();
  await expect(app.button("Save rule")).toBeEnabled();
});

test("the workspace list lets an owner retry a rejected deletion without losing the rule", async ({
  page,
  app,
}) => {
  await setup(app, page);
  app.data.rules.main = { [chat]: false };
  let attempts = 0;
  await page.route(rule + "?*", (route) => {
    if (++attempts === 1)
      return route.fulfill({ status: 409, json: error("Rule changed") });
    delete app.data.rules.main[chat];
    return route.fulfill({ json: saved(8) });
  });
  await app.open(list);
  const row = page.getByRole("row").filter({ hasText: chat });
  await expect(row).toContainText("Disabled");
  await app.button("Delete the rule for " + chat + "?").click();
  const confirm = page
    .getByRole("dialog")
    .getByRole("button", { name: "Delete rule" });
  await confirm.click();
  await expect(app.error("Rule changed")).toBeVisible();
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect(row).toContainText("Automatic");
  await expect(row).toContainText("Enabled");
  await expect(page).toHaveURL(/\/models\?view=workspace$/);
});

test("model comparisons sort by observed latency, success rate and input limits", async ({
  page,
  app,
}) => {
  await setup(app, page);
  const data = models();
  const insights = data[0].insights;
  Object.assign(insights.image.values, { input_usd: 1, output_usd: 3 });
  insights.image.windows["24h"] = { duration_ms: 310, success_pct: 80 };
  insights[chat].windows["24h"] = { duration_ms: 125, success_pct: 95 };
  await page.route(collection, (route) => route.fulfill({ json: data }));
  await app.open(list);
  const heading = (name) => page.getByRole("columnheader", { name });
  for (const [label, expected] of [
    ["Mean time", "310 ms"],
    ["Success", "95%"],
    ["Context / input", "32,000"],
    ["In / out", "$1 / $3"],
  ]) {
    const column = heading(new RegExp(label));
    await column.getByRole("button").click();
    await expect(column).toHaveAttribute("aria-sort", "descending");
    await expect(page.getByRole("row").nth(1)).toContainText(expected);
  }
  await app.snapshot();
  await app.open(detail());
  await expect(page.getByText("125 ms", { exact: true })).toBeVisible();
  await choose(combo(page, "Measurement window"), "30d");
  await expect(page.getByText("125 ms", { exact: true })).toHaveCount(0);
});

test("tiered pricing remains available without a flat per-token quote", async ({
  page,
  app,
}) => {
  await setup(app, page);
  await app.open(detail("tiered"));
  await expect(page.getByText(/No specifications reported/)).toHaveCount(0);
  await page.getByText("Public rates · Studio").click();
  await expect(page.getByText(/≥ 10,?000 input tokens/)).toBeVisible();
});

test("private overrides show their origin, freshness and applicable rates", async ({
  page,
  app,
}) => {
  await setup(app, page);
  const data = models({
    rates: [{ medium: "text", direction: "input", unit: "token", usd: 5 }],
  });
  const current = data[0].insights[chat];
  Object.assign(current, {
    times: { Provider: Math.floor(Date.now() / 1000) },
    stale: ["Provider"],
    sources: {
      context: "Provider",
      input_text: "Provider",
      output_text: "Provider",
    },
    model_id: "dialog",
    reasoning_efforts: [],
  });
  Object.assign(current.values, {
    input_text: true,
    output_text: true,
    input_usd: 5,
  });
  await page.route(collection, (r) => r.fulfill({ json: data }));
  await app.open(detail());
  await expect(page.getByText("Stale data from Provider.")).toBeVisible();
  await expect(page.getByText("No explicit levels")).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Model specifications" }),
  ).toHaveAttribute("href", /\/models\/catalog\/dialog$/);
  await page.getByText("Private rates · 1").click();
  await expect(
    page.getByText("$5.00 / 1M tokens", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText(/Last updated · Provider/)).toBeVisible();
});
