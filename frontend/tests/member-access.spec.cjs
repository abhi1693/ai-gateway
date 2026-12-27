const { test, expect } = require("./screen.cjs");
const { error, token } = require("./app-data.ts");
const { configureAlias } = require("./alias-data.ts");
const { accountCaching, config } = require("./cache-data.ts");
const { job, jobId } = require("./playground-data.ts");
const { costControls } = require("./cost-data.ts");

const link = (page, name) => page.getByRole("link", { name, exact: true });
const heading = (page, name) =>
  page.getByRole("heading", { name, exact: true });

test("removal clears the open workspace when the tab refreshes its account", async ({
  page,
  app,
}) => {
  app.setRole("member");
  app.data.tokens = [token({ name: "Team automation" })];
  await app.open("/tokens");
  await expect(link(page, "Team automation")).toBeVisible();
  await page.route("**/api/account", (route) =>
    route.fulfill({ status: 404, json: error("Workspace not found") }),
  );
  await page.evaluate(() =>
    window.dispatchEvent(new Event("visibilitychange")),
  );
  await expect(page.getByText("Unable to open workspace.")).toBeVisible();
  await expect(link(page, "Team automation")).toHaveCount(0);
  await expect(page).not.toHaveTitle(/Studio/);
  await expect(link(page, "Workspaces")).toBeVisible();
});

test("a billing reassignment hides a previously open workspace and disallowed account pages", async ({
  page,
  app,
}) => {
  await app.open("/tokens");
  await expect(link(page, "Add token")).toBeVisible();
  app.setRole("billing");
  await page.evaluate(() =>
    window.dispatchEvent(new Event("visibilitychange")),
  );
  await expect(page.getByText(/Your role only allows/)).toBeVisible();
  await expect(link(page, "Add token")).toHaveCount(0);
  await link(page, "Workspaces").click();
  await expect(heading(page, "Workspaces")).toBeVisible();
  await app.account("caching");
  await expect(page.getByText(/Your role only allows/)).toBeVisible();
  await expect(app.button("Save defaults")).toHaveCount(0);
});

test("members can inspect aliases without editing, deleting or running evaluations", async ({
  page,
  app,
}) => {
  app.setRole("member");
  configureAlias(app.data);
  await app.open("/aliases");
  await expect(link(page, "route")).toBeVisible();
  await expect(link(page, "Add alias")).toHaveCount(0);
  await expect(link(page, "Edit route")).toHaveCount(0);
  await link(page, "route").click();
  await expect(app.button("Overview")).toBeVisible();
  await expect(app.button("Evaluate")).toHaveCount(0);
  await expect(app.button("Delete")).toHaveCount(0);
  await app.open("/aliases/route/edit");
  await expect(link(page, "View aliases")).toBeVisible();
  await expect(app.button("Save alias")).toHaveCount(0);
});

test("members can read provider and model settings without opening credential or rule editors", async ({
  page,
  app,
}) => {
  app.setRole("member");
  await app.open("/providers/connections?provider=openai");
  await expect(heading(page, "OpenAI")).toBeVisible();
  await expect(link(page, "Add account")).toHaveCount(0);
  await app.open("/providers/connections/add");
  await expect(link(page, "View provider accounts")).toBeVisible();
  await app.snapshot();
  await app.open("/models?view=workspace");
  await expect(heading(page, "Models")).toBeVisible();
  await expect(link(page, "Add rule")).toHaveCount(0);
  await app.open("/models/add");
  await expect(link(page, "View models")).toBeVisible();
});

test("a direct link to create a token takes members back to read-only tokens", async ({
  page,
  app,
}) => {
  app.setRole("member");
  app.data.tokens = [token({ name: "Team automation" })];
  await app.open("/tokens/add");
  const back = link(page, "View API tokens");
  await expect(back).toBeVisible();
  await expect(app.button("Create token")).toHaveCount(0);
  await app.snapshot();
  await back.click();
  await expect(link(page, "Team automation")).toBeVisible();
  await expect(link(page, "Add token")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /revoke/i })).toHaveCount(0);
});

test("members see cache statistics without cache contents or controls", async ({
  page,
  app,
}) => {
  app.setRole("member");
  await page.route("**/api/workspace/caching", (route) =>
    route.fulfill({ json: config() }),
  );
  await page.route("**/api/account/caching", (route) =>
    route.fulfill({ json: accountCaching() }),
  );
  await app.open("/caching");
  await expect(heading(page, "Cache connections")).toBeVisible();
  for (const name of ["Add cache", "Edit defaults", "Add alias"])
    await expect(link(page, name)).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: /clear|delete|make default/i }),
  ).toHaveCount(0);
  await app.open("/caching/local");
  await expect(heading(page, "Storage")).toBeVisible();
  await expect(app.button("Test connection")).toHaveCount(0);
  await expect(heading(page, "Cached responses")).toHaveCount(0);
  await app.open("/caching/defaults/edit");
  await expect(link(page, "View caching")).toBeVisible();
  await app.account("caching");
  await expect(heading(page, "Gateway limits")).toBeVisible();
  await expect(app.button("Save defaults")).toHaveCount(0);
});

test("members see job status without saved output or restart controls", async ({
  page,
  app,
}) => {
  app.setRole("member");
  await page.route("**/api/workspace/jobs/" + jobId, (route) =>
    route.fulfill({ json: job() }),
  );
  await app.open("/jobs/" + jobId);
  await expect(page.getByRole("textbox", { name: "Job ID" })).toHaveValue(
    jobId,
  );
  await expect(heading(page, "Result")).toHaveCount(0);
  await expect(app.button("Restart job")).toHaveCount(0);
});

test("members can read saved comparisons without correcting spend", async ({
  page,
  app,
}) => {
  app.setRole("member");
  await page.route("**/api/workspace/costs/budgets*", (route) =>
    route.fulfill({ json: costControls }),
  );
  await page.route("**/api/workspace/costs/statements", (route) =>
    route.fulfill({ json: [] }),
  );
  await app.open("/overview?view=costs&section=statements");
  await expect(page.getByText("No comparisons saved.")).toBeVisible();
  await expect(app.button("Compare")).toHaveCount(0);
  await expect(page.getByLabel("Paste provider evidence as CSV")).toHaveCount(
    0,
  );
});

test("a billing reassignment replaces activity with costs in the current tab", async ({
  page,
  app,
}) => {
  const { unmeteredActivity } = require("./app-data.ts");
  await page.route("**/api/account/activity?*", (route) =>
    route.fulfill({ json: unmeteredActivity() }),
  );
  await app.account("activity");
  await expect(page.getByText("No token counts were reported.")).toBeVisible();
  app.setRole("billing");
  await page.evaluate(() =>
    window.dispatchEvent(new Event("visibilitychange")),
  );
  await expect(app.button("Breakdown")).toBeVisible();
  await expect(app.button("Trends")).toHaveCount(0);
  await expect(page.getByText("No token counts were reported.")).toHaveCount(0);
});

test("inconsistent role responses never expose an editor", async ({
  app,
  page,
}) => {
  app.data.role = "member";
  await app.open("/tokens/add");
  await expect(
    page.getByText("Your workspace or session changed. Refresh to continue."),
  ).toBeVisible();
  await expect(app.button("Create token")).toHaveCount(0);
  await expect(app.button("Try again")).toBeVisible();
});
