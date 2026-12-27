const { test, expect } = require("./screen.cjs");
const { choose } = require("./combobox.cjs");
const {
  config,
  connection,
  entries,
  list,
  answers,
  secondaryId,
  accountCaching,
  revision,
  connected,
  purged,
  tested,
} = require("./cache-data.ts");
const { error } = require("./app-data.ts");

const root = "**/api/workspace/caching";
const results = root + "/connections/local/entries";
const answer = results + "/*";
const defaults = "/caching/defaults/edit";
const local = "/caching/local";
const dialog = (page) => page.getByRole("dialog");
const combo = (page, name) => page.getByRole("combobox", { name, exact: true });
async function setup(page, settings = config()) {
  await page.route(root, (route) => route.fulfill({ json: settings }));
}

async function openEntries({ app, page }, items = entries(2)) {
  await setup(page);
  await page.route(results + "?*", (route) =>
    route.fulfill({
      json: list(items, new URL(route.request().url()).searchParams),
    }),
  );
  await app.open(local);
  await expect(app.button("View answer").first()).toBeVisible();
}

test("answer content is only fetched on demand and identical choices retain separate labels", async ({
  app,
  page,
}) => {
  const reads = [];
  const content = "<strong>read as text</strong>";
  await page.route(answer, (route) => {
    reads.push(new URL(route.request().url()).pathname);
    if (reads.length === 1)
      return route.fulfill({ json: answers(content, content) });
    if (reads.length === 2)
      return route.fulfill({ status: 404, json: error("Expired entry") });
    return route.fulfill({ status: 503, json: error("Store unavailable") });
  });
  const items = entries(2);
  await openEntries({ app, page }, items);
  const view = app.button("View answer").first();
  expect(reads).toHaveLength(0);
  await view.click();
  const modal = dialog(page);
  await expect(modal.getByText("Choice 1")).toBeVisible();
  await expect(modal.getByText("Choice 2")).toBeVisible();
  await expect(modal.getByText(content, { exact: true })).toHaveCount(2);
  await expect(modal.getByText("read as text", { exact: true })).toHaveCount(0);
  await expect(modal.getByRole("link", { name: "View trace" })).toHaveAttribute(
    "href",
    new RegExp(items[0].trace_id),
  );
  await page.keyboard.press("Escape");
  await expect(modal).toHaveCount(0);
  await view.click();
  await expect(
    modal.getByText("This cached response is no longer available."),
  ).toBeVisible();
  await expect(modal.getByText(content, { exact: true })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await app.button("View answer").last().click();
  await expect(app.error("Could not open the cached answer")).toBeVisible();
  expect(reads.map((path) => path.split("/").at(-1))).toEqual([
    items[0].trace_id,
    items[0].trace_id,
    items[1].trace_id,
  ]);
});

test("refresh moves an expired last page to the last remaining entries and filters from the start", async ({
  page,
  app,
}) => {
  const items = entries(31);
  await openEntries({ page, app }, items);
  await choose(combo(page, "Rows per page"), "25");
  await expect(page.getByText("1–25 of 31")).toBeVisible();
  await app.button("Next page").click();
  await expect(page.getByText("26–31 of 31")).toBeVisible();
  items.splice(15);
  await app.button("Refresh").click();
  await expect(page.getByText("1–15 of 15")).toBeVisible();
  await expect(app.button("View answer")).toHaveCount(15);
  const search = page.getByLabel("Search cached responses");
  await search.fill("main");
  await search.fill("draft");
  await expect(app.button("View answer")).toHaveCount(1);
  await expect(
    page.getByRole("link", { name: "Playground · Turn 1" }),
  ).toBeVisible();
  await search.fill("absent");
  await expect(page.getByText("No matching cached responses.")).toBeVisible();
});

test("unavailable storage prevents inspection and keeps the settings link available", async ({
  page,
  app,
}) => {
  await setup(
    page,
    config({
      connections: [connection({ available: false, driver: "retired" })],
      drivers: [],
    }),
  );
  await app.open(local);
  await expect(
    page.getByText("Could not load cached responses."),
  ).toBeVisible();
  await expect(app.button("Refresh")).toBeDisabled();
  await expect(app.button("View answer")).toHaveCount(0);
  await expect(
    page.getByRole("link", { name: "Workspace defaults" }),
  ).toHaveAttribute("href", app.workspaceRoot + defaults);
});

test("cache settings and entry listing recover independently after transient errors", async ({
  app,
  page,
}) => {
  let settings = 0;
  let attempts = 0;
  const offline = { status: 503, json: error("Unavailable") };
  await page.route(root, (route) =>
    route.fulfill(++settings === 1 ? offline : { json: config() }),
  );
  await page.route(results + "?*", (route) =>
    route.fulfill(
      ++attempts === 1
        ? offline
        : { json: list([], new URL(route.request().url()).searchParams) },
    ),
  );
  await app.open(local);
  await app.button("Try again").click();
  await expect(
    page.getByText("Could not load cached responses."),
  ).toBeVisible();
  await app.button("Refresh").click();
  await expect(page.getByText("No cached responses.")).toBeVisible();
  expect(attempts).toBe(2);
});

const selectPolicy = (page, name, label) =>
  page
    .getByRole("group", { name, exact: true })
    .getByRole("button", { name: label, exact: true })
    .click();
const ttl = (page) =>
  page.getByLabel("Time to live (seconds)", { exact: true });
const confirmation = (page, message) =>
  page.locator("[data-sonner-toast]").filter({ hasText: message });

test("account defaults cannot override a disabled gateway and repeated saves keep the latest revision", async ({
  page,
  app,
}) => {
  const settings = accountCaching();
  settings.gateway.prompt_cache_policy = "off";
  const updates = [];
  await page.route("**/api/account/caching", (route) => {
    const request = route.request();
    if (request.method() === "GET") return route.fulfill({ json: settings });
    updates.push(request.postDataJSON());
    return route.fulfill({ json: revision(4 + updates.length) });
  });
  await app.account("caching");
  await expect(
    page.getByText(/Disabled by gateway\. This setting/),
  ).toBeVisible();
  await selectPolicy(page, "Response caching", "Off");
  await expect(
    page.getByText(/Disables reuse in every workspace/),
  ).toBeVisible();
  await app.button("Save defaults").click();
  await expect(confirmation(page, "Account defaults saved.")).toBeVisible();
  await selectPolicy(page, "Response caching", "On by default");
  await choose(combo(page, "Reuse mode"), "deduplicate");
  await expect(ttl(page)).toHaveCount(0);
  await app.button("Save defaults").click();
  await expect.poll(() => updates.length).toBe(2);
  expect(updates[0]).toMatchObject({
    revision: 4,
    defaults: { response: "off" },
  });
  expect(updates[1]).toMatchObject({
    revision: 5,
    defaults: { response: "on", mode: "deduplicate" },
  });
});

test("workspace changes keep the account and workspace revisions and retain the draft after a conflict", async ({
  app,
  page,
}) => {
  const updates = [];
  await page.route(root, (route) => {
    if (route.request().method() === "GET")
      return route.fulfill({ json: config() });
    updates.push(route.request().postDataJSON());
    return route.fulfill({ status: 409, json: error("Reload before saving") });
  });
  await app.open(defaults);
  await selectPolicy(page, "Provider prompt caching", "Off");
  await expect(
    page.getByText("Disables reuse for every alias in this workspace."),
  ).toBeVisible();
  await selectPolicy(page, "Response caching", "Selected aliases");
  await choose(combo(page, "Default cache"), secondaryId);
  await ttl(page).fill("86401");
  await expect(app.button("Save defaults")).toBeDisabled();
  await ttl(page).fill("90");
  await app.button("Save defaults").click();
  await expect(app.error("Reload before saving")).toBeVisible();
  await expect(ttl(page)).toHaveValue("90");
  expect(updates).toEqual([
    {
      revision: 7,
      account_revision: 4,
      connection_id: secondaryId,
      defaults: { prompt: "off", response: "opt_in", ttl_seconds: 90 },
    },
  ]);
});

test("testing a connection is separate from saving and rejected changes keep the values available", async ({
  app,
  page,
}) => {
  await setup(page);
  const attempts = [];
  await page.route(root + "/test", (route) => {
    attempts.push(route.request().postDataJSON());
    return route.fulfill({ json: tested(attempts.length > 1) });
  });
  const writes = [];
  await page.route(root + "/connections", (route) => {
    writes.push(route.request().postDataJSON());
    return route.fulfill({ status: 403, json: error("Connection denied") });
  });
  await app.open("/caching/add");
  const name = page.getByLabel("Cache name", { exact: true });
  await name.fill(" docs ");
  await expect(app.button("Connect cache")).toBeDisabled();
  await name.fill(" Reports ");
  await page.getByLabel("Memory limit (MiB)").fill("16");
  const size = page.getByLabel("Maximum entry size (KiB)");
  await size.fill("513");
  await expect(app.button("Test cache")).toBeDisabled();
  await size.fill("128");
  await app.button("Test cache").click();
  await expect(app.error("The cache test failed.")).toBeVisible();
  await app.button("Test cache").click();
  await expect(page.getByText(/Write, read and delete in <1 ms/)).toBeVisible();
  expect(writes).toHaveLength(0);
  await page.getByLabel("Use as the workspace default").check();
  await app.button("Connect cache").click();
  await expect(app.error("Connection denied")).toBeVisible();
  await expect(name).toHaveValue(" Reports ");
  expect(attempts[0]).toEqual({
    name: "Reports",
    driver: "memory",
    memory_mib: 16,
    entry_kib: 128,
  });
  expect(writes).toEqual([{ ...attempts[0], make_default: true, revision: 7 }]);
});

test("deleting the workspace default requires a replacement and preserves the choice on conflict", async ({
  page,
  app,
}) => {
  const cold = connection({ id: "a".repeat(32), name: "Cold" });
  const settings = config({ connection_id: secondaryId });
  settings.connections.push(cold);
  await setup(page, settings);
  const requests = [];
  await page.route(root + "/connections/" + secondaryId + "?*", (route) => {
    const request = route.request();
    requests.push([
      request.method(),
      Object.fromEntries(new URL(request.url()).searchParams),
    ]);
    if (requests.length === 1)
      return route.fulfill({
        status: 409,
        json: error("Concurrent cache edit"),
      });
    settings.connection_id = cold.id;
    settings.revision++;
    settings.connections = settings.connections.filter(
      (c) => c.id !== secondaryId,
    );
    return route.fulfill({ status: 204 });
  });
  await app.open("/caching");
  await app.button("Delete cache Docs").click();
  const select = combo(page, "New default cache");
  await expect(select).toHaveValue("Local");
  await choose(select, cold.id);
  await app.button("Switch and delete").click();
  await expect(app.error("Concurrent cache edit")).toBeVisible();
  await expect(select).toHaveValue("Cold");
  await app.button("Switch and delete").click();
  await expect(dialog(page)).toHaveCount(0);
  await expect(
    page.getByRole("link", { name: "Docs", exact: true }),
  ).toHaveCount(0);
  await expect(app.button("Make Local the default")).toBeVisible();
  expect(requests).toEqual(
    Array(2).fill(["DELETE", { revision: "7", replacement_id: cold.id }]),
  );
});

test("removing a non-default connection never sends a replacement", async ({
  app,
  page,
}) => {
  const settings = config();
  await setup(page, settings);
  const writes = [];
  await page.route(root + "/connections/" + secondaryId + "?*", (route) => {
    writes.push(
      Object.fromEntries(new URL(route.request().url()).searchParams),
    );
    settings.connections.pop();
    return route.fulfill({ status: 204 });
  });
  await app.open("/caching");
  await app.button("Delete cache Docs").click();
  await dialog(page)
    .getByRole("button", { name: "Delete cache", exact: true })
    .click();
  await expect(confirmation(page, "Cache deleted.")).toBeVisible();
  expect(writes).toEqual([{ revision: "7" }]);
});

test("workspace clearing and alias clearing send different scopes and keep gateway defaults", async ({
  app,
  page,
}) => {
  const settings = config({ defaults: { response: "on" } });
  settings.connections[0].activity = {
    hits: 2,
    coalesced: 1,
    misses: 2,
    bypasses: { stream: 1 },
    avoided_usd: "0.06",
  };
  settings.connections[1].activity = {
    coalesced: 1,
    unpriced: 1,
    bypasses: { stream: 2 },
  };
  app.data.aliases.draft = {
    targets: [{ connection: "personal", model: "astra" }],
  };
  await setup(page, settings);
  const calls = [];
  await page.route(root + "/**/clear", (route) => {
    const request = route.request();
    calls.push([new URL(request.url()).pathname, request.postDataJSON()]);
    return route.fulfill({ json: purged(1) });
  });
  await page.route(root + "/clear", (route) => {
    calls.push([
      new URL(route.request().url()).pathname,
      route.request().postDataJSON(),
    ]);
    return route.fulfill({ json: purged(2) });
  });
  await app.open("/caching");
  await page.getByText("Costs, bypasses and provider reuse").click();
  await expect(page.getByText("3 of 4 avoided calls")).toBeVisible();
  await expect(page.getByText("$0.06", { exact: true })).toBeVisible();
  await app.button("Clear responses for draft?").click();
  await expect(dialog(page)).toContainText(
    "Remove responses routed through draft",
  );
  await app.button("Clear responses").click();
  await expect(dialog(page)).toHaveCount(0);
  await app.button("Clear all workspace caches?").click();
  await expect(dialog(page)).toContainText("chat history stay intact");
  await app.button("Clear all").click();
  await expect(dialog(page)).toHaveCount(0);
  expect(calls).toEqual([
    ["/api/workspace/caching/aliases/draft/clear", null],
    ["/api/workspace/caching/clear", { revision: 7 }],
  ]);
});

test("creating a cache navigates to the selected connection only after a successful write", async ({
  app,
  page,
}) => {
  const settings = config({ connections: [connection()] });
  await setup(page, settings);
  const changes = [];
  await page.route(root + "/connections", (route) => {
    const request = route.request().postDataJSON();
    changes.push(request);
    settings.connections.push(
      connection({ name: request.name, id: secondaryId }),
    );
    settings.connection_id = secondaryId;
    return route.fulfill({ json: connected(secondaryId) });
  });
  await page.route(
    root + "/connections/" + secondaryId + "/entries?*",
    (route) =>
      route.fulfill({
        json: list([], new URL(route.request().url()).searchParams),
      }),
  );
  await app.open("/caching/add");
  await page.getByLabel("Cache name").fill("Pinned");
  await page.getByLabel("Use as the workspace default").check();
  await app.snapshot();
  await app.button("Connect cache").click();
  await expect(
    page.getByRole("heading", { name: "Pinned", exact: true }),
  ).toBeVisible();
  await expect(page).toHaveURL(new RegExp("/caching/" + secondaryId + "$"));
  expect(changes).toHaveLength(1);
  expect(changes[0]).toMatchObject({
    name: "Pinned",
    make_default: true,
    revision: 7,
  });
});

test("a deleted cache link returns to the same workspace's list", async ({
  app,
  page,
}) => {
  await setup(page);
  await app.open("/caching/" + "d".repeat(32));
  await expect(
    page.getByRole("heading", { name: "Record unavailable" }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Back to list" }),
  ).toHaveAttribute("href", app.workspaceRoot + "/caching");
});

test("changing the default preserves workspace restrictions and refreshes eligible actions", async ({
  app,
  page,
}) => {
  const settings = config({
    defaults: { prompt: "off", response: "opt_in", ttl_seconds: 90 },
  });
  const writes = [];
  await page.route(root, (route) => {
    const request = route.request();
    if (request.method() === "GET") return route.fulfill({ json: settings });
    writes.push(request.postDataJSON());
    settings.connection_id = secondaryId;
    return route.fulfill({ json: revision(++settings.revision) });
  });
  await app.open("/caching");
  await app.button("Make Docs the default").click();
  await expect(app.button("Make Local the default")).toBeVisible();
  await expect(app.button("Make Docs the default")).toHaveCount(0);
  expect(writes).toEqual([
    {
      revision: 7,
      account_revision: 4,
      connection_id: secondaryId,
      defaults: settings.defaults,
    },
  ]);
});

test("shrinking the default warns about eviction and retains the primary connection", async ({
  app,
  page,
}) => {
  const settings = config({ connection_id: secondaryId });
  const writes = [];
  await setup(page, settings);
  await page.route(root + "/connections/" + secondaryId, (route) => {
    const request = route.request();
    writes.push([request.method(), request.postDataJSON()]);
    settings.connections[1].memory_mib = 16;
    return route.fulfill({ json: connected(secondaryId) });
  });
  await page.route(
    root + "/connections/" + secondaryId + "/entries?*",
    (route) =>
      route.fulfill({
        json: list([], new URL(route.request().url()).searchParams),
      }),
  );
  await app.open("/caching/" + secondaryId + "/edit");
  const memory = page.getByLabel("Memory limit (MiB)");
  await memory.fill("0");
  await expect(app.button("Save changes")).toBeDisabled();
  await memory.fill("16");
  await expect(
    page.getByText(/Lowering these limits removes entries/),
  ).toBeVisible();
  await expect(page.getByLabel("Use as the workspace default")).toBeDisabled();
  await app.snapshot();
  await app.button("Save changes").click();
  await expect(page).toHaveURL(new RegExp("/caching/" + secondaryId + "$"));
  await expect(page.getByText("No cached responses.")).toBeVisible();
  expect(writes).toEqual([
    [
      "PUT",
      {
        name: "Docs",
        driver: "memory",
        memory_mib: 16,
        entry_kib: 512,
        make_default: true,
        revision: 7,
      },
    ],
  ]);
});

test("form buttons and links have matching sizes", async ({ app, page }) => {
  await setup(page);
  await app.open(defaults);
  const cancel = page.getByRole("link", { name: "Cancel", exact: true });
  const save = app.button("Save defaults");
  await expect(cancel).toBeVisible();
  await expect(save).toBeVisible();
  const cancelBox = await cancel.boundingBox();
  const saveBox = await save.boundingBox();
  expect(saveBox.height).toEqual(cancelBox.height);
  expect(saveBox.y).toEqual(cancelBox.y);
});
