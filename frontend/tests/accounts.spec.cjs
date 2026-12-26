const { test, expect } = require("./screen.cjs");
const { signedIn, error } = require("./app-data.ts");

async function chooseAccount(app) {
  Object.assign(app.identity, signedIn());
  await app.account("workspaces");
  await app.button("Switch account").click();
}

test("an invalid label can be corrected without closing the account switcher", async ({
  app,
  page,
}) => {
  await chooseAccount(app);
  const search = page.getByRole("searchbox", { name: "Find account" });
  await search.fill("second@");
  await expect(app.button("Switch to Studio")).toBeVisible();
  await expect(app.button("Rename River")).toHaveCount(0);
  await search.clear();
  await expect(app.button("Switch to Account dddddd")).toBeVisible();
  await expect(app.button("Switch to personal@example.org")).toBeVisible();
  const account = app.identity.accounts[1];
  await app.button("Rename Studio").click();
  const label = page.getByLabel("Account label", { exact: true });
  await expect(label).toHaveValue("Studio");
  await page.route("**/auth/accounts/" + account.id, (route) => {
    const { label } = route.request().postDataJSON();
    if (label === "bad")
      return route.fulfill({ status: 422, json: error("Invalid label") });
    account.label = label.trim() || null;
    return route.fulfill({ status: 204 });
  });
  await label.fill("bad");
  await app.button("Save label").click();
  const validation = page.getByText(/Remove any hidden characters/);
  await expect(validation).toBeVisible();
  await expect(label).toBeFocused();
  await label.fill("Movies");
  await expect(validation).toHaveCount(0);
  await app.button("Save label").click();
  await expect(app.button("Rename Movies")).toBeFocused();
  await app.button("Rename Movies").click();
  await label.clear();
  await app.button("Save label").click();
  await expect(app.button("Switch to second@example.org")).toBeVisible();
  await expect(
    page.getByText("Account label removed.", { exact: true }),
  ).toBeVisible();
});

test("sign-in failures leave the user in the same account until the session expires", async ({
  app,
  page,
}) => {
  await chooseAccount(app);
  const select = app.button("Switch to Studio");
  const path = "**/auth/accounts/switch";
  await page.route(
    path,
    (route) => route.fulfill({ status: 500, json: error("Could not switch") }),
    { times: 1 },
  );
  await select.click();
  await expect(app.error("Could not switch")).toBeVisible();
  await page.route(path, (route) => route.abort(), { times: 1 });
  await select.click();
  await expect(app.error("Couldn’t update this sign-in")).toBeVisible();
  await page.route(path, (route) =>
    route.fulfill({ status: 403, json: error("Sign in again") }),
  );
  await page.route("https://router.invalid/", (route) =>
    route.fulfill({ contentType: "text/html", body: "Sign in" }),
  );
  await app.snapshot();
  await select.click();
  await expect(page).toHaveURL("https://router.invalid/");
});

test("registration after adding an unknown sign-in requires an explicit choice", async ({
  app,
  page,
}) => {
  await app.account("workspaces?account=registration-required");
  await expect(page.getByText("This sign-in isn’t registered.")).toBeVisible();
  await expect(page).toHaveURL(/\/account\/workspaces$/);
  await page.route("**/auth/accounts/add", (route) => {
    expect(route.request().postDataJSON()).toEqual({ create_account: true });
    return route.fulfill({
      json: { redirect: "https://router.invalid/register" },
    });
  });
  await page.route("**/register", (route) =>
    route.fulfill({ body: "Registration", contentType: "text/html" }),
  );
  await app.snapshot();
  await app.button("Create account").click();
  await expect(page).toHaveURL(/\/register$/);
});

test("sign-in cancellation keeps the current account and clears the URL marker", async ({
  app,
  page,
}) => {
  await app.account("workspaces?account=cancelled");
  await expect(page.getByText(/Sign-in cancelled/)).toBeVisible();
  await expect(page).toHaveURL(/\/account\/workspaces$/);
  await app.button("Switch account").click();
  await app.button("Rename River").click();
  await app.button("Cancel").click();
  await expect(app.button("Rename River")).toBeFocused();
  await app.button("Close accounts").click();
  await expect(app.button("Switch account")).toBeFocused();
});

test("signing out another identity returns to the current workspace list", async ({
  app,
  page,
}) => {
  await chooseAccount(app);
  await page.route("**/auth/accounts/remove", (route) => {
    const { account_id } = route.request().postDataJSON();
    expect(account_id).toBe(app.identity.accounts[1].id);
    app.identity.accounts = app.identity.accounts.filter(
      (a) => a.id !== account_id,
    );
    return route.fulfill({ status: 204 });
  });
  await app.snapshot();
  await app.button("Sign out of Studio").click();
  await expect(
    page.getByText("Account signed out.", { exact: true }),
  ).toBeVisible();
  await app.button("Switch account").click();
  await expect(app.button("Switch to Studio")).toHaveCount(0);
  await expect(app.button("Rename River")).toBeVisible();
});
