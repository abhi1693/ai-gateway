const { test, expect } = require("./screen.cjs");
const { error } = require("./app-data.ts");
const retry = "Try again";

const mismatched = "Your workspace or session changed. Refresh to continue.";
const tokens = "/tokens";
const workspace = "**/api/workspace";
const account = "**/api/account";
const login = "https://router.invalid/";

for (const mismatch of ["session", "workspace", "membership"]) {
  test(
    "a mismatched " +
      mismatch +
      " keeps scoped details out of both the page and its title",
    async ({ app, page }) => {
      const original = app.data;
      const personal = "/providers/connections/codex-personal";
      if (mismatch === "membership") app.identity.workspaces = [];
      await page.route(workspace, (route) => {
        const row = { ...original };
        if (mismatch === "session") row.csrf_token = "different-session";
        if (mismatch === "workspace") row.owner = "f".repeat(32);
        return route.fulfill({ json: row });
      });
      await app.open(personal);
      await expect(page.getByText(mismatched)).toBeVisible();
      await expect(
        page.getByRole("link", { name: "Workspaces" }),
      ).toHaveAttribute("href", app.root + "/workspaces");
      await expect(page.getByRole("navigation")).toHaveCount(0);
      await expect(page).toHaveTitle("Provider accounts · AI Gateway");
      await expect(page.getByText("personal", { exact: true })).toHaveCount(0);
    },
  );
}

for (const scope of ["workspace", "account"]) {
  test(
    scope +
      " access errors provide a retry that reads the active session again",
    async ({ app, page }) => {
      const request = scope === "workspace" ? workspace : account;
      await page.route(
        request,
        (route) =>
          route.fulfill({ status: 403, json: error("Access expired") }),
        { times: 1 },
      );
      if (scope === "workspace") await app.open(tokens);
      else await app.account("workspaces");
      await expect(app.error("Access expired")).toBeVisible();
      await expect(
        page.getByText("Unable to open " + scope + "."),
      ).toBeVisible();
      await app.button(retry).click();
      await expect(
        page.getByRole("heading", {
          name: scope === "workspace" ? "API tokens" : "Workspaces",
          exact: true,
        }),
      ).toBeVisible();
      await expect(app.error("Access expired")).toHaveCount(0);
    },
  );
}

test("a refused account lookup returns to the sign-in page without loading protected content", async ({
  app,
  page,
}) => {
  await page.route(account, (route) =>
    route.fulfill({ status: 401, json: error("Sign in again") }),
  );
  await page.route(login, (route) =>
    route.fulfill({ contentType: "text/html", body: "<h1>Sign in again</h1>" }),
  );
  await app.account("workspaces");
  await expect(page).toHaveURL(login);
  await expect(
    page.getByRole("heading", { name: "Sign in again" }),
  ).toBeVisible();
});

test("restoring a cached page refreshes workspace access before it can continue", async ({
  app,
  page,
}) => {
  await app.open(tokens);
  await expect(
    page.getByRole("heading", { name: "API tokens", exact: true }),
  ).toBeVisible();
  await page.route(workspace, (route) =>
    route.fulfill({ status: 403, json: error("Membership removed") }),
  );
  await page.evaluate(() =>
    window.dispatchEvent(
      new PageTransitionEvent("pageshow", { persisted: true }),
    ),
  );
  await expect(app.error("Membership removed")).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "API tokens", exact: true }),
  ).toHaveCount(0);
});

test("a lost network during session lookup never renders an unbound workspace", async ({
  app,
  page,
}) => {
  await page.route(account, (route) => route.abort("internetdisconnected"));
  await app.open(tokens);
  await expect(
    app.error("Could not reach AI Gateway. Please try again."),
  ).toBeVisible();
  await expect(page.getByText("Unable to open workspace.")).toBeVisible();
  await expect(page.getByRole("navigation")).toHaveCount(0);
});

test("an expired session while saving workspace edits returns to sign-in without confirming the change", async ({
  app,
  page,
}) => {
  await app.account("workspaces");
  await app.button("Edit Studio").click();
  await expect(page).toHaveURL(
    "https://router.invalid" +
      app.root +
      "/workspaces/" +
      app.data.owner +
      "/edit",
  );
  await page
    .getByRole("textbox", { name: "Name", exact: true })
    .fill("Changed workspace");
  const saved = [];
  await page.route("**/api/account/workspaces/" + app.data.owner, (route) => {
    saved.push(route.request().postDataJSON());
    return route.fulfill({ status: 401, json: error("Sign in again") });
  });
  await page.route(login, (route) =>
    route.fulfill({ contentType: "text/html", body: "<h1>Sign in again</h1>" }),
  );
  await app.button("Save changes").click();
  await expect(page).toHaveURL(login);
  await expect(
    page.getByRole("heading", { name: "Sign in again" }),
  ).toBeVisible();
  expect(saved).toMatchObject([{ name: "Changed workspace", version: 1 }]);
  await expect(page.getByText("Workspace updated.")).toHaveCount(0);
});

test("workspace add supports direct entry and browser history", async ({
  app,
  page,
}) => {
  await app.account("workspaces/add");
  const dialog = page.getByRole("dialog", { name: "New workspace" });
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page).toHaveURL(
    "https://router.invalid" + app.root + "/workspaces",
  );
  await app.button("New workspace").click();
  await expect(dialog).toBeVisible();
  await page.goBack();
  await expect(dialog).toHaveCount(0);
  await page.goForward();
  await expect(dialog).toBeVisible();
});
