const { choose } = require("./combobox.cjs");
const { test, expect } = require("./screen.cjs");
const { error, token } = require("./app-data.ts");
const { configureAlias } = require("./alias-data.ts");
const {
  created,
  secret,
  updated,
  revoked,
  permitted,
} = require("./token-data.ts");
const { models } = require("./catalog-data.ts");

const list = "/tokens";
const add = list + "/add";
const details = list + "/notebook";
const base = "**/api/workspace/tokens";
const current = base + "/notebook";
const catalog = "**/api/workspace/models";
const create = "Create token";
const grantAll = "Include all current and future provider accounts";
const aliasesOnly = "Limit this token to selected aliases";
const everyModel = "Allow all enabled models";
const check = (page, name) =>
  page.getByRole("checkbox", { name, exact: typeof name === "string" });
const input = (page, name) => page.getByRole("textbox", { name, exact: true });
const heading = (page, name) =>
  page.getByRole("heading", { name, exact: true });

test("creating a scoped token pins the chosen account, filters out unavailable models and shows the secret once", async ({
  app,
  page,
}) => {
  const writes = [];
  configureAlias(app.data);
  app.data.aliases.unlisted = { ...app.data.aliases.route, published: false };
  app.data.aliases.off = { ...app.data.aliases.route, enabled: false };
  app.data.managed_accounts = ["team"];
  await page.route(catalog, (route) =>
    route.fulfill({ json: [permitted, models()[0]] }),
  );
  await page.route(base, (route) => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().headers()["x-csrf-token"]).toBe(app.data.csrf_token);
    writes.push(route.request().postDataJSON());
    app.data.tokens = [created];
    return route.fulfill({ json: secret(created) });
  });
  await app.open(add);
  await input(page, "Token name").fill(" Briefing ");
  await check(page, aliasesOnly).check();
  await expect(app.button(create)).toBeDisabled();
  for (const name of ["off", "unlisted"])
    await expect(check(page, name)).toHaveCount(0);
  await check(page, "route").check();
  await check(page, grantAll).uncheck();
  await expect(page.getByText(/Select a single ChatGPT account/)).toBeVisible();
  await check(page, /team/).uncheck();
  await check(page, /main/).uncheck();
  await check(page, everyModel).uncheck();
  await expect(app.button(create)).toBeDisabled();
  await expect(check(page, "original")).toBeVisible();
  for (const name of ["old", "deprecated", "vendor/chat"])
    await expect(check(page, name)).toHaveCount(0);
  await page.getByRole("searchbox", { name: "Filter models" }).fill("AST");
  await expect(check(page, "original")).toHaveCount(0);
  await check(page, "astra").check();
  await page.getByRole("spinbutton", { name: "Token budget" }).fill("64000");
  await page
    .getByRole("spinbutton", { name: "Inference requests per minute" })
    .fill("12");
  await choose(page.getByRole("combobox", { name: "Reset" }), "day");
  await page.getByLabel(/Expires at/).fill("2099-04-25T13:00");
  const epoch = await page.evaluate(
    () => Date.parse("2099-04-25T13:00") / 1000,
  );
  await app.button(create).click();
  const field = input(page, "API token");
  await expect(field).toHaveValue(secret(created).token);
  await expect(field).toBeFocused();
  expect(writes).toEqual([
    {
      name: "Briefing",
      project: "_personal",
      policy: {
        aliases: ["route"],
        models: ["astra"],
        connections: ["codex/personal"],
        expires: epoch,
        rpm: 12,
        budget: 64000,
        period: "day",
        paused: false,
      },
    },
  ]);
  await app.button("Done").click();
  await expect(page).toHaveURL(/\/tokens\/briefing$/);
  await expect(heading(page, "Briefing")).toBeVisible();
  await expect(field).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText(secret(created).token);
  expect(
    await page.evaluate(() => JSON.stringify([localStorage, sessionStorage])),
  ).not.toContain(secret(created).token);
});

test("a project change resets previous grants and only allows the project's pinned Codex account", async ({
  app,
  page,
}) => {
  app.data.projects = { editors: ["codex"], frozen: [] };
  app.data.pins = { editors: "team" };
  app.data.native_projects = ["editors"];
  app.data.managed_accounts = ["team"];
  await page.route(catalog, (route) => route.fulfill({ json: [permitted] }));
  await app.open(add);
  await check(page, everyModel).uncheck();
  await check(page, "astra").check();
  const project = page.getByRole("combobox", { name: "Project", exact: true });
  await choose(project, "editors");
  await expect(check(page, /personal/)).toHaveCount(0);
  await expect(check(page, /team/)).not.toBeChecked();
  await expect(check(page, everyModel)).toBeChecked();
  await expect(page.getByText(/allows native Codex access/)).toBeVisible();
  await expect(
    page.getByText(/Select at least one provider account/),
  ).toBeVisible();
  await expect(app.button(create)).toBeDisabled();
  await check(page, /team/).check();
  await expect(app.button(create)).toBeEnabled();
  await choose(project, "frozen");
  await expect(
    page.getByRole("link", { name: "Connect a provider" }),
  ).toHaveAttribute(
    "href",
    "/w/" + app.data.owner + "/providers/connections/add",
  );
  await check(page, aliasesOnly).check();
  await expect(
    page.getByRole("link", { name: "Add an alias" }),
  ).toHaveAttribute("href", "/w/" + app.data.owner + "/aliases/add");
  await app.button("Cancel").click();
  await expect(page).toHaveURL(/\/tokens$/);
});
test("editing a paused token preserves stale grants until explicitly removed and restores retried catalogs", async ({
  app,
  page,
}) => {
  configureAlias(app.data);
  app.data.tokens = [
    token({
      project: "_personal",
      status: "paused",
      policy: {
        connections: ["codex/personal"],
        models: ["retired"],
        aliases: ["deleted-alias"],
        paused: true,
        rpm: 30,
        budget: 54000,
        period: "day",
        expires: Date.parse("2090-12-10T14:20:00Z") / 1000,
      },
    }),
  ];
  let reads = 0;
  const updates = [];
  await page.route(catalog, (route) => {
    reads += 1;
    return route.fulfill(
      reads === 1
        ? { status: 503, json: error("Catalog offline") }
        : {
            json:
              reads === 2
                ? [{ ...permitted, error: "Partial catalog" }]
                : [permitted],
          },
    );
  });
  await page.route(current, (route) => {
    expect(route.request().method()).toBe("PUT");
    const body = route.request().postDataJSON();
    updates.push(body);
    if (updates.length === 1)
      return route.fulfill({ status: 400, json: error("Connection changed") });
    app.data.tokens[0] = { ...app.data.tokens[0], ...body };
    return route.fulfill({ json: updated(app.data.tokens[0]) });
  });
  await app.open(details + "/edit");
  await expect(check(page, "deleted-alias · Unavailable")).toBeChecked();
  const retry = app.button("Retry unavailable catalogs");
  await retry.click();
  await expect(check(page, "retired (currently unavailable)")).toBeChecked();
  await retry.click();
  await expect(retry).toHaveCount(0);
  const save = app.button("Save changes");
  await check(page, "deleted-alias · Unavailable").click();
  await expect(check(page, "deleted-alias · Unavailable")).toHaveCount(0);
  await expect(save).toBeDisabled();
  await check(page, "route").check();
  await check(page, "retired (currently unavailable)").click();
  await expect(check(page, "retired (currently unavailable)")).toHaveCount(0);
  await expect(save).toBeDisabled();
  await check(page, "astra").check();
  await input(page, "Token name").fill("Research work");
  await save.click();
  await expect(app.error("Connection changed")).toBeVisible();
  await expect(check(page, "astra")).toBeChecked();
  await save.click();
  await expect(page).toHaveURL(/\/tokens\/notebook$/);
  await expect(heading(page, "Research work")).toBeVisible();
  await expect(app.button("Resume")).toBeVisible();
  expect(updates).toHaveLength(2);
  expect(updates[0]).toEqual(updates[1]);
  expect(updates[1]).toEqual({
    project: "_personal",
    name: "Research work",
    policy: {
      paused: true,
      connections: ["codex/personal"],
      models: ["astra"],
      aliases: ["route"],
      rpm: 30,
      budget: 54000,
      period: "day",
      expires: Date.parse("2090-12-10T14:20:00Z") / 1000,
    },
  });
});

test("rotation only reveals a successful new secret, and Done does not leave it in browser history", async ({
  app,
  page,
}) => {
  const item = token({ project: "_personal" });
  app.data.tokens = [item];
  const payload = secret(item);
  let requests = 0;
  await page.route(current + "/rotate", (route) => {
    expect(route.request().method()).toBe("POST");
    requests += 1;
    if (requests === 1)
      return route.fulfill({ status: 404, json: error("Token unavailable") });
    return route.fulfill({ json: payload });
  });
  await app.open(list);
  await page.getByRole("link", { name: "Notebook", exact: true }).click();
  const confirm = app.button("Rotate Notebook?");
  await confirm.click();
  await app.button("Cancel").click();
  expect(requests).toBe(0);
  await confirm.click();
  await app.button("Rotate").click();
  await expect(app.error("Token unavailable")).toBeVisible();
  await expect(input(page, "API token")).toHaveCount(0);
  await app.button("Rotate").click();
  await expect(input(page, "API token")).toHaveValue(payload.token);
  await expect(input(page, "API token")).not.toBeEditable();
  await app.button("Done").click();
  await expect(heading(page, "Notebook")).toBeVisible();
  await expect(input(page, "API token")).toHaveCount(0);
  await page.goBack();
  await expect(page).toHaveURL(/\/tokens$/);
  await expect(input(page, "API token")).toHaveCount(0);
  expect(requests).toBe(2);
});

for (const origin of [list, details]) {
  test(
    "revoking a token from " +
      origin +
      " requires confirmation and retries failed deletion without exposing a secret",
    async ({ app, page }) => {
      app.data.tokens = [
        token({
          project: "_personal",
          policy: { aliases: [], connections: [], period: "month" },
        }),
      ];
      const deletes = [];
      await page.route(current, (route) => {
        deletes.push(route.request().method());
        if (deletes.length === 1)
          return route.fulfill({
            status: 500,
            json: error("Could not revoke"),
          });
        app.data.tokens = [];
        return route.fulfill({ json: revoked });
      });
      await app.open(origin);
      await app.button("Revoke Notebook?").click();
      await expect(page.getByText(/Saved results stay in Jobs/)).toBeVisible();
      await app.button("Revoke").click();
      await expect(app.error("Could not revoke")).toBeVisible();
      await app.button("Revoke").click();
      await expect(page).toHaveURL(/\/tokens$/);
      await expect(
        page.getByText("Create a token for your first application."),
      ).toBeVisible();
      await expect(input(page, "API token")).toHaveCount(0);
      expect(deletes).toEqual(["DELETE", "DELETE"]);
    },
  );
}

test("the detail view reflects pause and resume, then closes those actions at expiry", async ({
  app,
  page,
}) => {
  await page.clock.install();
  const item = token({
    project: "_personal",
    last_used: Math.floor(Date.now() / 1000) - 120,
    policy: { period: "month", expires: Math.floor(Date.now() / 1000) + 90 },
  });
  app.data.tokens = [item];
  const changes = [];
  await page.route(current + "/status", (route) => {
    const { paused } = route.request().postDataJSON();
    changes.push(paused);
    item.policy.paused = paused;
    item.status = paused ? "paused" : "active";
    return route.fulfill({ json: updated(item) });
  });
  await app.open(details);
  await app.button("Pause").click();
  await expect(page.getByText("Paused", { exact: true })).toBeVisible();
  await app.button("Resume").click();
  await expect(page.getByText("Active", { exact: true })).toBeVisible();
  expect(changes).toEqual([true, false]);
  await page.clock.fastForward(101000);
  await expect(page.getByText("Expired", { exact: true })).toBeVisible();
  await expect(app.button("Pause")).toHaveCount(0);
  await expect(app.button("Rotate Notebook?")).toHaveCount(0);
  await expect(app.button("Revoke Notebook?")).toBeEnabled();
});

for (const suffix of ["", "/edit"]) {
  test(
    "a removed token at " +
      details +
      suffix +
      " cannot be recreated through a stale bookmark",
    async ({ app, page }) => {
      await app.open(details + suffix);
      await expect(heading(page, "Record unavailable")).toBeVisible();
      await expect(
        page.getByRole("link", { name: "Back to list" }),
      ).toHaveAttribute("href", "/w/" + app.data.owner + list);
      await expect(app.button(create)).toHaveCount(0);
      await expect(app.button("Save changes")).toHaveCount(0);
    },
  );
}

test("a retired provider must be removed explicitly without granting future accounts", async ({
  app,
  page,
}) => {
  app.data.tokens = [
    token({
      project: "_personal",
      policy: { connections: ["provider/retired", "codex/personal"] },
    }),
  ];
  const writes = [];
  await page.route(current, (route) => {
    const submitted = route.request().postDataJSON();
    writes.push(submitted.policy);
    app.data.tokens[0].policy = submitted.policy;
    return route.fulfill({ json: updated(app.data.tokens[0]) });
  });
  await app.open(details + "/edit");
  const save = app.button("Save changes");
  await expect(save).toBeDisabled();
  await expect(check(page, grantAll)).not.toBeChecked();
  await expect(check(page, /personal/)).toBeChecked();
  const retired = check(page, "provider/retired · Unavailable");
  await expect(retired).toBeChecked();
  await retired.click();
  await expect(retired).toHaveCount(0);
  await save.click();
  await expect(page).toHaveURL(/\/tokens\/notebook$/);
  expect(writes).toMatchObject([{ connections: ["codex/personal"] }]);
});

test("the unrestricted defaults survive a rejected token name and a retry", async ({
  app,
  page,
}) => {
  const writes = [];
  await page.route(base, (route) => {
    writes.push(route.request().postDataJSON());
    if (writes.length === 1)
      return route.fulfill({ status: 400, json: error("Name already taken") });
    app.data.tokens = [created];
    return route.fulfill({ json: secret(created) });
  });
  await app.open(add);
  await check(page, aliasesOnly).check();
  await check(page, aliasesOnly).uncheck();
  await check(page, /personal/).uncheck();
  await expect(app.button(create)).toBeDisabled();
  await check(page, grantAll).check();
  await check(page, everyModel).uncheck();
  await check(page, everyModel).check();
  const name = input(page, "Token name");
  await name.fill("Existing");
  await app.button(create).click();
  await expect(app.error("Name already taken")).toBeVisible();
  await expect(input(page, "API token")).toHaveCount(0);
  await expect(name).toHaveValue("Existing");
  await name.fill("Briefing");
  await app.button(create).click();
  await expect(input(page, "API token")).toHaveValue(secret(created).token);
  expect(writes).toHaveLength(2);
  expect(writes[1].policy).toEqual({
    aliases: null,
    connections: null,
    models: null,
    rpm: null,
    budget: null,
    period: "month",
    expires: null,
    paused: false,
  });
});

test("an unavailable provider catalog does not revoke a saved model and Cancel discards edits", async ({
  app,
  page,
}) => {
  const item = token({
    project: "research",
    policy: {
      connections: ["codex/personal"],
      models: ["astra"],
      period: "month",
    },
  });
  app.data.tokens = [item];
  app.data.projects = { research: ["codex"] };
  await page.route(catalog, (route) =>
    route.fulfill({
      json: [
        {
          source: permitted.source,
          error: "Model lookup failed",
          models: null,
        },
      ],
    }),
  );
  await app.open(details + "/edit");
  await expect(app.button("Retry unavailable catalogs")).toBeVisible();
  await expect(check(page, "astra (currently unavailable)")).toBeChecked();
  await input(page, "Token name").fill("Discarded");
  await app.button("Cancel").click();
  await expect(page).toHaveURL(/\/tokens\/notebook$/);
  await expect(heading(page, "Notebook")).toBeVisible();
  await expect(page.getByText("research", { exact: true })).toBeVisible();
  await expect(page.getByText("astra", { exact: true })).toBeVisible();
});

test("sorting by last request keeps unused credentials distinct and uses the default monthly period", async ({
  app,
  page,
}) => {
  app.data.tokens = [
    token({ name: "New token" }),
    token({
      name: "Used token",
      id: "used",
      last_used: Math.floor(Date.now() / 1000) - 12,
      policy: { connections: ["provider/main", "codex/personal"] },
    }),
  ];
  await app.open(list);
  const order = page.getByRole("columnheader", { name: "Last request" });
  const sort = app.button("Last request");
  const first = page.getByRole("row").nth(1);
  await sort.click();
  await expect(order).toHaveAttribute("aria-sort", "descending");
  await expect(first).toContainText("Used token");
  await expect(first).toContainText("main, personal");
  await sort.click();
  await expect(order).toHaveAttribute("aria-sort", "ascending");
  await expect(first).toContainText("New token");
  await expect(first).toContainText("Never");
  await page.getByRole("link", { name: "New token", exact: true }).click();
  await expect(
    page.getByText("Tokens this month", { exact: true }),
  ).toBeVisible();
});
