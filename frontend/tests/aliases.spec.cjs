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
