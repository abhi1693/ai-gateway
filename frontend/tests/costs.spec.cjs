const { test, expect } = require("./screen.cjs");
const { choose } = require("./combobox.cjs");
const { budget } = require("./budget-data.ts");
const { error, costs, token } = require("./app-data.ts");
const {
  charge,
  charges,
  comparison,
  components,
  connection,
  costControls,
  costReport,
  history,
  proposal,
} = require("./cost-data.ts");

const workspace = "**/api/workspace/costs/";
const statements = workspace + "statements";
const header = "call_id,revision,reference,usd";
const sample = charge();

async function reconcile(page, app, rows = []) {
  await page.route(workspace + "budgets*", (route) =>
    route.fulfill({ json: costControls }),
  );
  await page.route(statements, (route) => route.fulfill({ json: rows }));
  await app.open("/overview?view=costs&section=statements");
  await expect(
    page.getByRole("heading", { name: "Compare a provider statement" }),
  ).toBeVisible();
}

test("invalid generation evidence identifies the rejected row before asking for a preview", async ({
  page,
  app,
}) => {
  await reconcile(page, app);
  const csv = page.getByLabel("Paste provider evidence as CSV");
  const submit = app.button("Preview changes");
  const valid = [sample.id, "1", sample.reference, "0.15"];
  for (const content of [
    "call,reference,usd",
    [header, ...Array(251).fill(valid.join(","))].join("\n"),
  ]) {
    await csv.fill(content);
    await submit.click();
    await expect(page.getByRole("alert").filter({ hasText: /./ })).toHaveText(
      "Use the four columns shown and up to 250 calls.",
    );
  }
  await csv.fill(header);
  await submit.click();
  await expect(page.getByRole("alert").filter({ hasText: /./ })).toHaveText(
    "Add at least one call.",
  );
  for (const [column, value] of [
    [0, "bad-id"],
    [1, "1.5"],
    [1, "0"],
    [2, "with spaces"],
    [3, "-1"],
    [4, "unexpected"],
  ]) {
    const row = [...valid];
    row[column] = value;
    await csv.fill([header, valid.join(","), row.join(",")].join("\n"));
    await submit.click();
    await expect(page.getByRole("alert").filter({ hasText: /./ })).toHaveText(
      "Check the values in row 3.",
    );
  }
});

test("edited CSV evidence invalidates confirmation and only applies the reviewed revision", async ({
  page,
  app,
}) => {
  const requests = [];
  await page.route(workspace + "corrections", (route) => {
    const data = route.request().postDataJSON();
    requests.push(data);
    return route.fulfill({ json: proposal(!!data.confirm, sample.id, "0.02") });
  });
  await reconcile(page, app);
  const csv = page.getByLabel("Paste provider evidence as CSV");
  const submit = app.button("Preview changes");
  const confirm = app.button("Confirm correction");
  const row = [sample.id, " 2 ", sample.reference, "0.15"].join(",");
  await csv.fill(header + "\r\n" + row);
  await submit.click();
  await expect(page.getByText(/Release \$0.02/)).toBeVisible();
  await csv.fill(header + "\n" + row.replace(" 2 ", "3"));
  await expect(confirm).toHaveCount(0);
  await submit.click();
  await app.button("Cancel").click();
  await expect(confirm).toHaveCount(0);
  await submit.click();
  await confirm.click();
  await expect(page.getByText("Cost correction applied.")).toBeVisible();
  const request = (revision) => ({
    reason: "provider_evidence",
    entries: [
      {
        call_id: sample.id,
        revision,
        reference: sample.reference,
        usd: "0.15",
      },
    ],
  });
  expect(requests).toEqual([
    request(2),
    request(3),
    request(3),
    { ...request(3), confirm: proposal(false).confirm },
  ]);
});

test("a statement comparison preserves full UTC days and can be deleted after a failed attempt", async ({
  app,
  page,
}) => {
  const saved = [];
  let attempts = 0;
  await reconcile(page, app, saved);
  await page.route(statements, (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    const { provider, connection_id, start, end, usd } = comparison;
    expect(route.request().postDataJSON()).toEqual({
      provider,
      connection_id,
      start,
      end,
      usd,
    });
    saved.push(comparison);
    return route.fulfill({ status: 201, json: comparison });
  });
  await page.route(statements + "/" + comparison.id, (route) => {
    expect(route.request().method()).toBe("DELETE");
    if (!attempts++)
      return route.fulfill({ status: 409, json: error("Comparison busy") });
    saved.pop();
    return route.fulfill({ status: 204 });
  });
  const account = page.getByRole("combobox", { name: "Provider account" });
  await expect(account).toBeDisabled();
  await choose(
    page.getByRole("combobox", { name: "Provider", exact: true }),
    "openai",
  );
  await choose(account, connection);
  await page.getByLabel("From", { exact: true }).fill("2025-01-01");
  await page.getByLabel("Through", { exact: true }).fill("2025-01-03");
  await page.getByLabel("Statement total (USD)").fill("0.50");
  await app.button("Compare").click();
  const table = page.getByRole("table", { name: "statements" });
  for (const text of [
    "Production",
    "2025-01-01 – 2025-01-03",
    "Incomplete history",
    "$0.15",
  ])
    await expect(table).toContainText(text);
  await table.getByRole("button", { name: "Delete" }).click();
  const modal = page.getByRole("dialog");
  await modal.getByRole("button", { name: "Delete" }).click();
  await expect(modal).toContainText("Comparison busy");
  await modal.getByRole("button", { name: "Delete" }).click();
  await expect(page.getByText("Statement deleted.")).toBeVisible();
  await expect(page.getByText("No comparisons saved.")).toBeVisible();
});

test("repricing only includes selected eligible calls and navigation clears the selection", async ({
  page,
  app,
}) => {
  const writer = charge({ basis: null });
  const editor = charge({
    id: "aa".repeat(16),
    model: "Editor",
    state: "unpriced",
    usd: null,
    reason: "Missing input price",
  });
  const locked = [
    { channel: "local", state: "local" },
    { state: "pending", success: null },
    { state: "reported" },
    { reserved: "0.12" },
    { basis: "Provider evidence" },
    { basis: "OpenRouter credits" },
    { basis: "xAI usage" },
  ].map((fields, index) =>
    charge({
      ...fields,
      id: String(index).repeat(32),
      model: "Restricted " + index,
    }),
  );
  const posted = [];
  await page.route(workspace + "calls?*", (route) => {
    const q = new URL(route.request().url()).searchParams;
    const next = q.get("page") === "2";
    const rows =
      q.get("sort") === "cost" ? [writer] : [writer, editor, ...locked];
    return route.fulfill({
      json: next
        ? charges([charge({ model: "Older" })])
        : charges(rows, true, true),
    });
  });
  await page.route(workspace + "corrections", (route) => {
    posted.push(route.request().postDataJSON());
    return route.fulfill({ json: proposal(false) });
  });
  await app.open("/overview?view=costs&section=calls");
  const table = page.getByRole("table", { name: "provider charges" });
  await expect(table.getByRole("checkbox")).toHaveCount(2);
  await expect(table).toContainText("Pending");
  await expect(table).toContainText("Missing input price");
  await expect(page.getByText(/Individual calls cover/)).toBeVisible();
  const reprice = (call) =>
    table.getByRole("checkbox", { name: "Reprice " + call.id });
  await reprice(editor).check();
  await reprice(writer).check();
  await expect(page.getByText(/Reprice 2 selected calls/)).toBeVisible();
  await reprice(editor).uncheck();
  const preview = app.button("Preview changes");
  await preview.click();
  await expect(app.button("Confirm correction")).toBeVisible();
  expect(posted).toEqual([
    {
      reason: "apply_private_rates",
      entries: [{ call_id: writer.id, revision: 1 }],
    },
  ]);
  await app.button("Next page").click();
  await expect(app.button("Older")).toBeVisible();
  await expect(preview).toHaveCount(0);
  await expect(app.button("Confirm correction")).toHaveCount(0);
  await choose(page.getByRole("combobox", { name: "Call order" }), "cost");
  await expect(table.getByRole("button", { name: "Writer" })).toBeVisible();
  await expect(app.button("Previous page")).toBeDisabled();
  await expect(reprice(writer)).not.toBeChecked();
});

test("a revised call has a rate breakdown and correction history, and switching reasons drops the old preview", async ({
  page,
  app,
}) => {
  app.data.connection_ids = { "OpenAI production": connection };
  const revised = charge({
    lines: components,
    revision: 2,
    usd: "0.15",
    alias_path: ["write", "draft"],
    internal_usd: "0.02",
    benchmark: true,
  });
  await page.route(workspace + "calls?*", (route) =>
    route.fulfill({ json: charges([revised]) }),
  );
  await page.route(workspace + "calls/" + sample.id + "/adjustments", (route) =>
    route.fulfill({ json: history }),
  );
  const posted = [];
  await page.route(workspace + "corrections", (route) => {
    const data = route.request().postDataJSON();
    posted.push(data);
    return route.fulfill({ json: proposal(false) });
  });
  await app.open("/overview?view=costs&section=calls");
  await app.button(revised.model).click();
  await expect(
    page.getByText(/Provider evidence.*\$0.10 → \$0.15/i),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Edit rates" })).toHaveAttribute(
    "href",
    /\/models\/.+\/edit$/,
  );
  await expect(page.getByRole("link", { name: "Open log" })).toHaveAttribute(
    "href",
    /evaluation/,
  );
  const details = page.getByRole("table", { name: "price components" });
  for (const unit of [" / 1M", " / 1K", " / unit"])
    await expect(details).toContainText(unit);
  const reason = page.getByRole("combobox", { name: "Correct charge" });
  const amount = page.getByLabel("Confirmed charge in USD");
  await amount.fill("0.25");
  await app.button("Preview changes").click();
  await expect(app.button("Confirm correction")).toBeVisible();
  await choose(reason, "confirmed_no_charge");
  await expect(amount).toHaveCount(0);
  await expect(app.button("Confirm correction")).toHaveCount(0);
  await app.button("Preview changes").click();
  await expect(app.button("Confirm correction")).toBeVisible();
  const entry = { call_id: sample.id, revision: 2 };
  expect(posted).toEqual([
    {
      reason: "provider_evidence",
      entries: [{ ...entry, reference: sample.reference, usd: "0.25" }],
    },
    { reason: "confirmed_no_charge", entries: [entry] },
  ]);
  await app.button("Close details").click();
  await expect(details).toHaveCount(0);
});

test("account call details expose a scoped log but never workspace correction controls", async ({
  page,
  app,
}) => {
  const failed = charge({
    success: false,
    reason: "Provider disconnected",
    tokens: null,
    connection_id: null,
  });
  const stream = charge({
    id: "b".repeat(32),
    model: "Voice",
    source: "socket",
    channel: "subscription",
  });
  await page.route("**/api/account/costs/calls?*", (route) =>
    route.fulfill({ json: charges([failed, stream]) }),
  );
  await app.account("activity?view=costs&section=calls");
  const table = page.getByRole("table", { name: "provider charges" });
  await expect(table).toContainText("Failed");
  await expect(table.getByRole("checkbox")).toHaveCount(0);
  await expect(app.button("Reconcile")).toHaveCount(0);
  await app.button(failed.model).click();
  const log = page.getByRole("link", { name: "Open log" });
  await expect(log).toHaveAttribute(
    "href",
    new RegExp("workspace_id=" + app.data.owner),
  );
  await expect(app.button("Preview changes")).toHaveCount(0);
  await app.button(stream.model).click();
  await expect(log).toHaveCount(0);
  await expect(
    page.getByRole("link", { name: "Request total" }),
  ).toHaveAttribute("href", /o\/[a-f0-9]{32}\/activity.+trace_id=/);
  await app.button(stream.model).click();
  await expect(app.button("Close details")).toHaveCount(0);
});

test("zero-dollar spending groups distinguish non-metered use and unresolved charges on drill-down", async ({
  page,
  app,
}) => {
  await page.route(workspace + "budgets*", (route) =>
    route.fulfill({ json: costControls }),
  );
  await page.route("**/api/workspace/costs?*", (route) => {
    const q = new URL(route.request().url()).searchParams;
    return route.fulfill({
      json: costReport(q.get("traffic") === "all" ? 1 : 0),
    });
  });
  await page.route(workspace + "calls?*", (route) =>
    route.fulfill({ json: charges([]) }),
  );
  await app.open(
    "/overview?view=costs&group=connection&traffic=live&alias=~unattributed&model=retired",
  );
  for (const text of [
    "No metered spend in this period.",
    "1 subscription · 100 tokens",
    "1 local · 300 tokens",
    "Local allocation $0.02 · 1 of 1 calls",
  ])
    await expect(page.getByText(text, { exact: true })).toBeVisible();
  await expect(
    page.getByText(/Incomplete history\. Coverage starts/),
  ).toBeVisible();
  await app.button("Alias · Unattributed").click();
  await app.button("Model · retired").click();
  await choose(page.getByRole("combobox", { name: "Cost traffic" }), "all");
  await expect(
    page.getByText(/No positive charges could be confirmed/),
  ).toBeVisible();
  await expect(app.button("Review 1 unresolved")).toBeVisible();
  const table = page.getByRole("table", { name: "spending groups" });
  await expect(table).toContainText(connection.slice(0, 8));
  await table.getByRole("button", { name: "Production" }).click();
  await expect(page.getByText("No calls match these filters.")).toBeVisible();
  await expect(page).toHaveURL(/section=calls.*connection=/);
  expect(Object.fromEntries(new URL(page.url()).searchParams)).toEqual({
    view: "costs",
    period: "month",
    group: "connection",
    section: "calls",
    traffic: "all",
    connection,
  });
  await app.button("Provider account · Production").click();
  await expect(page).not.toHaveURL(/&connection=/);
});

test("a UTC report exports only the scoped range and allows retry after an export failure", async ({
  app,
  page,
}) => {
  const queries = [];
  await page.route("**/api/account/costs/export?*", (route) => {
    queries.push(
      Object.fromEntries(new URL(route.request().url()).searchParams),
    );
    if (queries.length === 1)
      return route.fulfill({ status: 503, json: error("Report unavailable") });
    return route.fulfill({ body: header + "\r\n", contentType: "text/csv" });
  });
  await app.account("activity?view=costs&workspace_id=" + app.data.owner);
  const period = page.getByRole("combobox", { name: "Cost period" });
  await choose(period, "custom");
  const from = page.getByLabel("From UTC");
  const through = page.getByLabel("Through UTC");
  await from.fill("2025-01-01");
  await through.fill("2025-01-03");
  await expect(through).toHaveValue("2025-01-03");
  await expect(from).toHaveAttribute("max", "2025-01-03");
  const exportButton = app.button("Export calls");
  await exportButton.click();
  await expect(app.error("Report unavailable")).toBeVisible();
  const downloaded = page.waitForEvent("download");
  await exportButton.click();
  expect((await downloaded).suggestedFilename()).toBe("gateway-costs.csv");
  const expected = {
    workspace_id: app.data.owner,
    period: "custom",
    start: String(comparison.start),
    end: String(comparison.end),
    group: "workspace",
  };
  expect(queries).toEqual([expected, expected]);
  await choose(period, "today");
  await expect(from).toHaveCount(0);
  const q = new URL(page.url()).searchParams;
  expect(q.get("period")).toBe("today");
  expect(q.has("start") || q.has("end")).toBe(false);
});

test("a missing provider account is labelled in statement history", async ({
  page,
  app,
}) => {
  await reconcile(page, app, [
    { ...comparison, connection_id: "retired", incomplete: false },
  ]);
  const table = page.getByRole("table", { name: "statements" });
  await expect(table).toContainText("Deleted account");
  await expect(table).not.toContainText("Incomplete history");
});

test("token spending attributes reservations, local usage and the matching monthly allowance", async ({
  app,
  page,
}) => {
  const active = token();
  app.data.tokens = [active];
  const usage = costReport();
  const metered = {
    ...costs.current,
    metered: 1,
    calls: 1,
    priced: 1,
    estimated: "6",
    known: "6",
  };
  const current = {
    ...usage.current,
    calls: 3,
    metered: 1,
    priced: 1,
    known: "6",
    estimated: "6",
    reserved: "2",
  };
  const model = {
    id: "writer",
    name: "Writer",
    current: metered,
    previous: null,
  };
  await page.route("**/api/workspace/costs?*", (route) =>
    route.fulfill({
      json: { ...usage, current, groups: [...usage.groups, model] },
    }),
  );
  const limit = budget({ scope: "token", subject: active.id, period: "month" });
  const other = budget({
    id: "second",
    scope: "token",
    subject: "other-token",
    period: "month",
    available: "8",
  });
  await page.route(workspace + "budgets*", (route) =>
    route.fulfill({ json: { ...costControls, budgets: [other, limit] } }),
  );
  await app.open("/tokens/" + active.id);
  const summary = page.getByRole("region", { name: "Costs this month" });
  for (const text of [
    "Known API spend$6.00",
    "Reserved$2.00",
    "Subscription calls1",
    "Local calls1",
    "Local allocation$0.02",
    "Monthly budget left$12.00 of $20.00",
    "Top modelWriter",
  ])
    await expect(summary).toContainText(text);
  const link = await summary
    .getByRole("link", { name: "View costs" })
    .getAttribute("href");
  expect(Object.fromEntries(new URL(link, page.url()).searchParams)).toEqual({
    token: active.id,
    group: "model",
    view: "costs",
  });
});

test("deleted workspaces keep their breakdown without offering a raw call export", async ({
  app,
  page,
}) => {
  const id = "ef".repeat(16);
  const name = "Old studio (deleted)";
  const data = costReport();
  data.incomplete = false;
  data.retained_workspaces = { [id]: name };
  await page.route("**/api/account/costs?*", (route) => {
    const q = new URL(route.request().url()).searchParams;
    const selected = q.get("workspace_id") === id;
    return route.fulfill({
      json: {
        ...data,
        groups: [
          {
            ...data.groups[0],
            id: selected ? "openai" : id,
            name: selected ? "OpenAI" : name,
          },
        ],
      },
    });
  });
  await page.route("**/api/account/costs/calls?*", (route) =>
    route.fulfill({ json: charges([], false, true) }),
  );
  await app.account("activity?view=costs");
  await expect(app.button(name)).toBeVisible();
  await expect(
    page.getByText(/Exports include calls from active workspaces only/),
  ).toBeVisible();
  await expect(app.button("Export calls")).toBeEnabled();
  await app.button(name).click();
  await expect(app.button("OpenAI")).toBeVisible();
  await expect(
    page.getByRole("combobox", { name: "Workspace", exact: true }),
  ).toHaveValue(name);
  await expect(app.button("Export calls")).toBeDisabled();
  const url = new URL(page.url());
  expect(url.searchParams.get("workspace_id")).toBe(id);
  expect(url.searchParams.get("group")).toBe("provider");
  await app.button("Provider calls").click();
  await expect(
    page.getByText(/Deleting a workspace removes its individual calls/),
  ).toBeVisible();
  await choose(page.getByRole("combobox", { name: "Workspace", exact: true }), {
    label: "All workspaces",
  });
  await expect(app.button("Export calls")).toBeEnabled();
});

test("preview historical catalog rates before confirming a missing charge", async ({
  page,
  app,
}) => {
  const row = charge({
    state: "unknown",
    usd: null,
    provider: "custom",
    reason: "Missing text input rate",
  });
  await page.route(workspace + "calls?*", (r) =>
    r.fulfill({ json: charges([row]) }),
  );
  const posted = [];
  await page.route(workspace + "corrections", (r) => {
    const body = r.request().postDataJSON();
    posted.push(body);
    return r.fulfill({ json: proposal(!!body.confirm) });
  });
  await app.open("/overview?view=costs&section=calls");
  await app.button(row.model).click();
  await choose(
    page.getByRole("combobox", { name: "Correct charge" }),
    "apply_catalog_rates",
  );
  await app.button("Preview changes").click();
  await expect(app.button("Confirm correction")).toBeVisible();
  expect(posted).toEqual([
    {
      reason: "apply_catalog_rates",
      entries: [{ call_id: row.id, revision: 1 }],
    },
  ]);
  await app.button("Confirm correction").click();
  await expect.poll(() => posted.length).toBe(2);
  expect(posted[1].confirm).toBe(proposal(false).confirm);
});
