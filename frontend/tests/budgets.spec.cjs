const { test, expect } = require("./screen.cjs");
const { budget, budgets, windows } = require("./budget-data.ts");
const { accountQuota, error } = require("./app-data.ts");
const { saved } = require("./catalog-data.ts");
const { choose } = require("./combobox.cjs");

const combo = (page, name) => page.getByRole("combobox", { name, exact: true });
const field = (page, name) => page.getByLabel(name, { exact: true });
const reported = (page, text) =>
  page.locator("[data-sonner-toast]").filter({ hasText: text });
const row = (page, text) => page.getByRole("row").filter({ hasText: text });
const now = Math.floor(Date.now() / 1000);

async function open(
  { app, page },
  { account = false, rows = [], write, choices = budgets(account, rows) } = {},
) {
  const path = "/api/" + (account ? "account" : "workspace") + "/costs/budgets";
  await page.route("**" + path + "**", (route) => {
    const request = route.request();
    if (request.method() === "GET") return route.fulfill({ json: choices });
    if (!write) throw new Error("Unexpected budget write");
    return write(route, request);
  });
  if (account) await app.account("budgets");
  else await app.open("/budgets");
  await expect(app.button("New budget")).toBeEnabled();
}

test("a budget must be positive, including amounts with twelve fractional digits", async ({
  app,
  page,
}) => {
  const writes = [];
  await open(
    { app, page },
    {
      write: (route, req) => {
        writes.push(req.postDataJSON());
        return route.fulfill({ json: budget({ limit_usd: "0.000000000001" }) });
      },
    },
  );
  await app.button("New budget").click();
  await expect(page).toHaveURL(/\/budgets\/add$/);
  const amount = field(page, "Limit in USD");
  for (const zero of ["0", "0.000000000000"]) {
    await amount.fill(zero);
    await app.button("Create budget").click();
    expect(writes).toEqual([]);
    await expect(amount).toBeFocused();
    expect(await amount.evaluate((input) => input.validationMessage)).toContain(
      "greater than zero",
    );
  }
  await amount.fill("0.000000000001");
  await app.button("Create budget").click();
  await expect(reported(page, "Budget created.")).toBeVisible();
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({
    limit_usd: "0.000000000001",
    scope: "workspace",
    subject: app.data.owner,
    mode: "track",
    period: "month",
  });
});

test("a model budget resets dependent choices and validates the counting margin and reset period", async ({
  app,
  page,
}) => {
  const writes = [];
  await open(
    { app, page },
    {
      write: (route, req) => {
        writes.push(req.postDataJSON());
        return route.fulfill({ json: budget(req.postDataJSON()) });
      },
    },
  );
  await app.button("New budget").click();
  const create = app.button("Create budget");
  await choose(combo(page, "Applies to"), "model");
  const provider = combo(page, "Provider");
  const model = combo(page, "Model");
  await choose(model, "astra");
  await choose(provider, "custom");
  await expect(
    page.getByText("No models available.", { exact: false }),
  ).toBeVisible();
  await expect(create).toBeDisabled();
  await choose(provider, "openai");
  await expect(model).toHaveAttribute("data-value", "");
  await choose(model, "vendor/chat");
  await field(page, "Limit in USD").fill("3.25");
  const count = field(page, "Reset every");
  await count.fill("13");
  await expect(page.getByText("Choose 1 to 12 months.")).toBeVisible();
  await choose(combo(page, "Reset unit"), "hour");
  await expect(page.getByText(/Next reset .*UTC/)).toBeVisible();
  await choose(combo(page, "When the limit is reached"), "enforce");
  await choose(combo(page, "Input token counting"), "adaptive");
  const margin = field(page, "Safety margin (%)");
  await margin.fill("101");
  await expect(
    page.getByText("Enter a whole percentage from 0 to 100."),
  ).toBeVisible();
  await create.click();
  await expect(margin).toBeFocused();
  await margin.fill("25");
  await expect(page.getByText(/reserve for 1,250 plus/)).toBeVisible();
  await create.click();
  await expect(reported(page, "Budget created.")).toBeVisible();
  expect(writes).toEqual([
    {
      scope: "model",
      subject: "vendor/chat",
      provider: "openai",
      mode: "enforce",
      token_counting: "adaptive",
      safety_margin_pct: 25,
      period: "hour",
      period_count: 13,
      limit_usd: "3.25",
    },
  ]);
});

test("stale model budget edits preserve the target, revision, provider and typed amount on retry", async ({
  app,
  page,
}) => {
  const current = budget({
    scope: "model",
    subject: "vendor/chat",
    provider: "openai",
    period_count: 2,
    mode: "enforce",
    token_counting: "accurate",
    safety_margin_pct: 25,
  });
  const writes = [];
  await open(
    { app, page },
    {
      rows: [current],
      write: (route, req) => {
        writes.push({
          body: req.postDataJSON(),
          method: req.method(),
          path: new URL(req.url()).pathname,
        });
        if (writes.length === 1)
          return route.fulfill({
            status: 409,
            json: error("Budget changed. Reload before editing."),
          });
        return route.fulfill({
          json: budget({ ...current, limit_usd: "4", revision: 12 }),
        });
      },
    },
  );
  const entry = row(page, "vendor/chat");
  await expect(entry).toContainText("Accurate · +25%");
  await expect(entry).toContainText("Model · OpenAI");
  await expect(entry.getByRole("progressbar")).toHaveAttribute(
    "aria-valuetext",
    /30% used/,
  );
  await app.button("Edit budget for vendor/chat · Every 2 days").click();
  await expect(page).toHaveURL(
    "https://router.invalid" +
      app.workspaceRoot +
      "/budgets/" +
      current.id +
      "/edit",
  );
  await page.reload();
  await expect(combo(page, "Provider")).toBeDisabled();
  await expect(field(page, "Model")).toHaveValue("vendor/chat");
  await expect(field(page, "Limit in USD")).toHaveValue("20");
  await field(page, "Limit in USD").fill("4");
  await app.button("Save changes").click();
  await expect(app.error("Budget changed.")).toBeVisible();
  await expect(field(page, "Limit in USD")).toHaveValue("4");
  await app.button("Save changes").click();
  await expect(reported(page, "Budget updated.")).toBeVisible();
  expect(writes).toHaveLength(2);
  expect(writes[0]).toEqual(writes[1]);
  expect(writes[0]).toMatchObject({
    path: "/api/workspace/costs/budgets/policy-1",
    method: "PUT",
    body: {
      revision: 11,
      provider: "openai",
      subject: "vendor/chat",
      limit_usd: "4",
      safety_margin_pct: 25,
    },
  });
});

test("a failed budget deletion leaves the row in place and retries with the original revision", async ({
  app,
  page,
}) => {
  const rows = [
    budget({ scope: "token", subject: "removed-token", period: "month" }),
  ];
  const deleted = [];
  await open(
    { app, page },
    {
      rows,
      write: (route, req) => {
        deleted.push([
          req.method(),
          new URL(req.url()).searchParams.get("revision"),
        ]);
        if (deleted.length === 1)
          return route.fulfill({
            status: 403,
            json: error("Budget access revoked"),
          });
        rows.pop();
        return route.fulfill({ status: 204 });
      },
    },
  );
  await app.button("Delete budget for removed-token").click();
  const remove = page
    .getByRole("dialog")
    .getByRole("button", { name: "Delete budget" });
  await remove.click();
  await expect(app.error("Budget access revoked")).toBeVisible();
  await expect(remove).toBeEnabled();
  await remove.click();
  await expect(page.getByText("No budgets set.")).toBeVisible();
  expect(deleted).toEqual([
    ["DELETE", "11"],
    ["DELETE", "11"],
  ]);
});

test("account budgets let the owner choose a workspace and do not leak the workspace header", async ({
  app,
  page,
}) => {
  const writes = [];
  await open(
    { app, page },
    {
      account: true,
      write: (route, req) => {
        writes.push({
          header: req.headers()["x-workspace-id"],
          body: req.postDataJSON(),
        });
        return route.fulfill({ json: budget({ ...req.postDataJSON() }) });
      },
    },
  );
  await app.button("New budget").click();
  await expect(combo(page, "Applies to")).toHaveAttribute(
    "data-value",
    "account",
  );
  await choose(combo(page, "Applies to"), "workspace");
  await choose(combo(page, "Workspace"), app.data.owner);
  await field(page, "Limit in USD").fill("8.75");
  await app.button("Create budget").click();
  await expect(reported(page, "Budget created.")).toBeVisible();
  expect(writes).toHaveLength(1);
  expect(writes[0].header).toBeUndefined();
  expect(writes[0].body).toMatchObject({
    scope: "workspace",
    subject: app.data.owner,
    limit_usd: "8.75",
  });
});

test("account-wide policies retain their empty subject on edits and deletions", async ({
  app,
  page,
}) => {
  const rows = [
    budget({ scope: "account", subject: "", period: "hour", period_count: 12 }),
  ];
  const changes = [];
  await open(
    { app, page },
    {
      account: true,
      rows,
      write: (route, req) => {
        const method = req.method();
        const url = new URL(req.url());
        if (method === "PUT") {
          const update = req.postDataJSON();
          changes.push([method, update.revision, update.subject]);
          rows[0] = budget({
            ...rows[0],
            ...update,
            revision: update.revision + 1,
          });
          return route.fulfill({ json: rows[0] });
        }
        changes.push([method, url.searchParams.get("revision")]);
        rows.pop();
        return route.fulfill({ status: 204 });
      },
    },
  );
  await app.button("Edit budget for All workspaces · Every 12 hours").click();
  await field(page, "Limit in USD").fill("5.00");
  await app.button("Save changes").click();
  await expect(reported(page, "Budget updated.")).toBeVisible();
  await app.button("Delete budget for All workspaces").click();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Delete budget" })
    .click();
  await expect(page.getByText("No budgets set.")).toBeVisible();
  expect(changes).toEqual([
    ["PUT", 11, ""],
    ["DELETE", "12"],
  ]);
});

const subscriptionPath = "**/api/workspace/providers/*/quota-budget";
async function subscriptions(
  { page, app },
  {
    caps = {},
    tracked = {},
    reports = { personal: accountQuota(now) },
    rejectFirst = false,
  } = {},
) {
  const writes = [];
  app.data.subscriptions = Object.keys(reports);
  for (const name of Object.keys(reports)) {
    app.data.quota_caps[name] = name === "personal" ? caps : {};
    app.data.quota_tracking[name] = name === "personal" ? tracked : {};
    await page.route(
      "**/api/workspace/providers/" + name + "/usage**",
      (route) => route.fulfill({ json: reports[name] }),
    );
  }
  await page.route(subscriptionPath, (route) => {
    const request = route.request();
    const name = new URL(request.url()).pathname.split("/").at(-2);
    const update = request.postDataJSON();
    writes.push({ name, ...update });
    if (rejectFirst && writes.length === 1)
      return route.fulfill({
        status: 409,
        json: error("Subscription policy changed"),
      });
    app.data.quota_caps[name] = update.quota_caps;
    app.data.quota_tracking[name] = update.quota_tracking;
    return route.fulfill({ json: saved(++app.data.revision) });
  });
  await open({ page, app });
  return writes;
}

async function newSubscription({ page, app }) {
  await app.button("New budget").click();
  await choose(combo(page, "Applies to"), "subscription");
}

test("creating a subscription budget requires a measured period and clears errors when switching accounts", async ({
  page,
  app,
}) => {
  const writes = await subscriptions(
    { page, app },
    { reports: { personal: accountQuota(now), quiet: windows([]) } },
  );
  await newSubscription({ page, app });
  const create = app.button("Create budget");
  await expect(create).toBeEnabled();
  await create.click();
  await expect(page.getByText("Enter at least one limit.")).toBeVisible();
  await choose(combo(page, "Provider account"), "quiet");
  await expect(
    page.getByText("No usage windows available for this account."),
  ).toBeVisible();
  await expect(page.getByText("Enter at least one limit.")).toHaveCount(0);
  await expect(create).toBeDisabled();
  await choose(combo(page, "Provider account"), "personal");
  await field(page, "Weekly limit (%)").fill("90");
  await field(page, "5-hour limit (%)").fill("75");
  await choose(combo(page, "5-hour policy"), "enforce");
  await create.click();
  await expect(reported(page, "Budget created.")).toBeVisible();
  await expect(row(page, "Weekly")).toContainText("Track only");
  await expect(row(page, "5-hour")).toContainText("Enforce");
  expect(writes).toEqual([
    {
      name: "personal",
      revision: 7,
      quota_caps: { 300: 75 },
      quota_tracking: { 10080: 90 },
    },
  ]);
});

test("full subscription edits distinguish no change, removed limits, policy-only changes and new periods", async ({
  page,
  app,
}) => {
  const writes = await subscriptions(
    { page, app },
    { caps: { 300: 50, 10080: 85 }, tracked: { 1440: 75 } },
  );
  const dialog = page.getByRole("dialog");
  await newSubscription({ page, app });
  await expect(field(page, "Daily limit (%)")).toHaveValue("75");
  await app.button("Save changes").click();
  await expect(dialog).toHaveCount(0);
  expect(writes).toEqual([]);
  await newSubscription({ page, app });
  await field(page, "Weekly limit (%)").clear();
  await choose(combo(page, "Daily policy"), "enforce");
  await field(page, "5-hour limit (%)").fill("51");
  await app.button("Save changes").click();
  await expect(reported(page, "Budget changes saved.")).toBeVisible();
  await expect(row(page, "Weekly")).toHaveCount(0);
  await expect(row(page, "Daily")).toContainText("Enforce");
  expect(writes[0]).toEqual({
    name: "personal",
    revision: 7,
    quota_caps: { 300: 51, 1440: 75 },
    quota_tracking: {},
  });
  await newSubscription({ page, app });
  await field(page, "Weekly limit (%)").fill("92");
  await app.button("Save changes").click();
  await expect(reported(page, "Budget created.")).toBeVisible();
  await expect(row(page, "Weekly")).toContainText("92%");
  expect(writes[1]).toEqual({
    name: "personal",
    revision: 8,
    quota_caps: { 300: 51, 1440: 75 },
    quota_tracking: { 10080: 92 },
  });
});

test("editing one window preserves the other tracked and enforced limits on a rejected write and retry", async ({
  page,
  app,
}) => {
  const writes = await subscriptions(
    { page, app },
    { caps: { 300: 90 }, tracked: { 1440: 85, 10080: 70 }, rejectFirst: true },
  );
  await app.button("Edit budget for OpenAI · personal · Weekly").click();
  await expect(field(page, "Reset every")).toHaveValue("7 days");
  await field(page, "Limit (%)").fill("80");
  await choose(combo(page, "When the limit is reached"), "enforce");
  await expect(
    page.getByText("Stop direct requests", { exact: false }),
  ).toBeVisible();
  await app.button("Save changes").click();
  await expect(app.error("Subscription policy changed")).toBeVisible();
  await expect(field(page, "Limit (%)")).toHaveValue("80");
  await app.button("Save changes").click();
  await expect(reported(page, "Budget updated.")).toBeVisible();
  await expect(row(page, "Weekly")).toContainText("Enforce");
  expect(writes).toHaveLength(2);
  expect(writes[0]).toEqual({
    name: "personal",
    revision: 7,
    quota_caps: { 300: 90, 10080: 80 },
    quota_tracking: { 1440: 85 },
  });
  expect(writes[1]).toEqual(writes[0]);
  await app.button("Delete budget for OpenAI · personal · Daily").click();
  await expect(page.getByText(/Other limits stay in place/)).toBeVisible();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Delete budget" })
    .click();
  await expect(row(page, "Daily")).toHaveCount(0);
  expect(writes[2]).toEqual({
    name: "personal",
    revision: 8,
    quota_caps: { 300: 90, 10080: 80 },
    quota_tracking: {},
  });
});

test("the highest matching usage wins, while expired or unmeasured windows stay unknown", async ({
  page,
  app,
}) => {
  await subscriptions(
    { page, app },
    {
      caps: { 300: 60, 1440: 85, 10080: 95, 45: 55 },
      reports: {
        personal: windows([
          {
            label: "first",
            minutes: 300,
            used_percent: 31,
            resets_at: now + 300,
          },
          {
            label: "second",
            minutes: 300,
            used_percent: 70,
            resets_at: now + 600,
          },
          {
            label: "expired",
            minutes: 1440,
            used_percent: 22,
            resets_at: now - 100,
          },
          { label: "missing", minutes: 10080, used_percent: null },
        ]),
      },
    },
  );
  await expect(row(page, "5-hour")).toContainText("70% / 60%");
  await expect(row(page, "5-hour")).toContainText("At limit");
  await expect(row(page, "5-hour")).toContainText(
    "ChatGPT Plus Pro subscription",
  );
  for (const [period, limit] of [
    ["Weekly", 95],
    ["Daily", 85],
    ["45-minute", 55],
  ]) {
    await expect(row(page, period)).toContainText("Unknown / " + limit + "%");
    await expect(row(page, period).getByRole("progressbar")).toHaveCount(0);
  }
  await app.button("Edit budget for OpenAI · personal · 45-minute").click();
  await expect(field(page, "Reset every")).toHaveValue("45 minutes");
  await expect(page.getByText("Usage unavailable")).toBeVisible();
  await app.button("Cancel").click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("removing a limit with no recent usage keeps tracking independent of enforcement", async ({
  app,
  page,
}) => {
  const writes = await subscriptions(
    { page, app },
    {
      caps: { 300: 80 },
      tracked: { 10080: 45 },
      reports: {
        personal: windows(
          [{ label: "weekly", minutes: 10080, used_percent: 0 }],
          null,
        ),
      },
    },
  );
  await newSubscription({ app, page });
  await expect(
    page.getByText("Usage unavailable", { exact: true }),
  ).toBeVisible();
  await field(page, "5-hour limit (%)").clear();
  await app.button("Save changes").click();
  await expect(reported(page, "Budget deleted.")).toBeVisible();
  await expect(row(page, "5-hour")).toHaveCount(0);
  await expect(row(page, "Weekly")).toContainText("0% / 45%");
  expect(writes).toEqual([
    {
      name: "personal",
      revision: 7,
      quota_caps: {},
      quota_tracking: { 10080: 45 },
    },
  ]);
});

test("combined limits are searchable by policy, provider, quota window and remaining spend", async ({
  app,
  page,
}) => {
  app.data.quota_caps.personal = { 300: 90, 10080: 90 };
  await page.route("**/api/workspace/providers/personal/usage**", (route) =>
    route.fulfill({
      json: windows([{ label: "session", minutes: 300, used_percent: 55 }]),
    }),
  );
  const rows = Array.from({ length: 9 }, (_, i) =>
    budget({
      id: "policy-" + i,
      scope: "model",
      subject: "chat-" + i,
      provider: i === 0 ? "removed" : null,
      mode: i === 0 ? "enforce" : "track",
      spent: String(i + 1),
      reserved: "1",
      available: String(18 - i),
    }),
  );
  await open({ app, page }, { rows });
  const search = field(page, "Search budgets");
  await search.fill("no such match");
  await expect(page.getByText("No matching results.")).toBeVisible();
  await search.fill("ChatGPT Plus Pro");
  await expect(row(page, "Weekly")).toContainText("Unknown / 90%");
  await expect(row(page, "5-hour")).toContainText("35%");
  await search.fill("chat-0");
  await expect(row(page, "chat-0")).toContainText("Model · removed");
  await expect(row(page, "chat-0")).toContainText("Estimated");
  await search.fill("chat-1");
  await expect(row(page, "chat-1")).toContainText("All providers");
});

test("an enforced token policy uses the selected identifier even when labels match", async ({
  page,
  app,
}) => {
  const choices = budgets();
  choices.subjects.token["second-id"] = "Notebook";
  const writes = [];
  await open(
    { app, page },
    {
      choices,
      write: (route, req) => {
        writes.push(req.postDataJSON());
        return route.fulfill({ json: budget(req.postDataJSON()) });
      },
    },
  );
  await app.button("New budget").click();
  await choose(combo(page, "Applies to"), "token");
  await choose(combo(page, "API token"), { label: "Notebook · second-i" });
  await field(page, "Limit in USD").fill("50");
  await choose(combo(page, "When the limit is reached"), "enforce");
  await app.button("Create budget").click();
  await expect(reported(page, "Budget created.")).toBeVisible();
  expect(writes[0]).toMatchObject({
    scope: "token",
    subject: "second-id",
    mode: "enforce",
    token_counting: "estimated",
    safety_margin_pct: 10,
  });
});

test("a retired model stays identifiable and locked when its catalog is absent", async ({
  app,
  page,
}) => {
  const current = budget({
    scope: "model",
    subject: "archive/text",
    provider: null,
  });
  const choices = budgets(false, [current]);
  delete choices.subjects.provider;
  delete choices.subjects.model;
  const writes = [];
  await open(
    { app, page },
    {
      choices,
      write: (route, request) => {
        writes.push(request.postDataJSON());
        return route.fulfill({
          json: budget({ ...current, limit_usd: "18", revision: 12 }),
        });
      },
    },
  );
  await row(page, "archive/text")
    .getByRole("button", { name: /Edit budget/ })
    .click();
  await expect(combo(page, "Provider")).toBeDisabled();
  await expect(field(page, "Model")).toHaveValue("archive/text");
  await expect(field(page, "Model")).not.toBeEditable();
  await field(page, "Limit in USD").fill("18");
  await app.button("Save changes").click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({
    subject: "archive/text",
    scope: "model",
    provider: null,
    limit_usd: "18",
    revision: 11,
  });
});
