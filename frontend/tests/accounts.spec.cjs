const { test, expect } = require("./screen.cjs");
const { accountToken } = require("./trace-data.ts");
const { budget, budgets } = require("./budget-data.ts");
const { costReport } = require("./cost-data.ts");
const {
  signedIn,
  signedOut,
  registration,
  error,
  unmeteredActivity,
} = require("./app-data.ts");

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
      json: registration("https://router.invalid/register"),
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

const home = "https://router.invalid/";

test("a cancelled sign-in permits another attempt without creating an account", async ({
  app,
  page,
}) => {
  const session = signedOut();
  await page.route("**/auth/accounts", (route) =>
    route.fulfill({ json: session }),
  );
  await page.route("**/auth/accounts/add", (route) => {
    expect(route.request().postDataJSON()).toEqual({ create_account: false });
    expect(route.request().headers()["x-csrf-token"]).toBe(session.csrf_token);
    return route.fulfill({ json: registration(home + "sign-in") });
  });
  await page.route("**/sign-in", (route) => route.fulfill({ status: 204 }));
  await page.goto(home + "?account=cancelled");
  await expect(
    page.getByText("Sign-in cancelled. Your accounts are unchanged."),
  ).toBeVisible();
  const add = app.button("Add account");
  const handoff = page.waitForResponse(home + "sign-in");
  await add.click();
  expect((await handoff).request().isNavigationRequest()).toBe(true);
  await expect(add).toBeEnabled();
  await expect(
    page.getByRole("heading", { name: "Choose an account" }),
  ).toBeVisible();
});

test("registration retries after an unavailable server and opens the identity provider", async ({
  app,
  page,
}) => {
  await page.route("**/auth/accounts", (route) =>
    route.fulfill({ status: 401, json: error("Sign in required") }),
  );
  await page.route("**/auth/register", (route) =>
    route.fulfill({ json: registration(home + "join") }),
  );
  await page.route(
    "**/auth/register",
    (route) => route.fulfill({ status: 503, json: error("Unavailable") }),
    { times: 1 },
  );
  await page.route("**/join", (route) => route.fulfill({ status: 204 }));
  await page.goto(home + "?registration=required");
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    "No account found.",
  );
  await app.button("Create account").click();
  await expect(app.error("Registration could not start.")).toBeVisible();
  const redirected = page.waitForRequest(home + "join");
  await app.button("Create account").click();
  expect((await redirected).isNavigationRequest()).toBe(true);
  await expect(app.button("Opening registration…")).toBeDisabled();
});

test("a rejected choice leaves the other signed-in accounts available", async ({
  app,
  page,
}) => {
  const session = signedOut();
  await page.route("**/auth/accounts", (route) =>
    route.fulfill({ json: session }),
  );
  await page.route("**/auth/accounts/switch", (route) => {
    expect(route.request().postDataJSON()).toEqual({
      account_id: session.accounts[0].id,
    });
    return route.fulfill({
      status: 422,
      json: error("This account is no longer available."),
    });
  });
  await page.goto(home + "?account=registration-required");
  await expect(page.getByText("This sign-in isn’t registered.")).toBeVisible();
  await page.getByRole("button", { name: /River/ }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText(
    "This account is no longer available.",
  );
  await expect(page.getByRole("button", { name: /Studio/ })).toBeEnabled();
  await expect(page).toHaveURL(home + "?account=registration-required");
});

test("renames in another tab refresh labels while sign-out returns to the account picker", async ({
  app,
  page,
}) => {
  await chooseAccount(app);
  await expect(app.button("Switch to Studio")).toBeVisible();
  const peer = await page.context().newPage();
  await peer.route(home + "peer", (route) =>
    route.fulfill({ body: "Signed in", contentType: "text/html" }),
  );
  try {
    await peer.goto(home + "peer");
    const broadcast = (kind) =>
      peer.evaluate((data) => {
        const channel = new BroadcastChannel("ai-gateway-session");
        channel.postMessage(data);
        channel.close();
      }, kind);
    app.identity.accounts[1].label = "Second";
    await broadcast("label");
    await expect(app.button("Switch to Second")).toBeVisible();
    await expect(page).toHaveURL(/\/account\/workspaces$/);
    await page.route("**/auth/accounts", (route) =>
      route.fulfill({ json: signedOut() }),
    );
    await app.snapshot();
    await broadcast("changed");
    await expect(page).toHaveURL(home);
    await expect(
      page.getByRole("heading", { name: "Choose an account" }),
    ).toBeVisible();
  } finally {
    await peer.close();
  }
});

test("removing the active account leaves other sign-ins for explicit selection", async ({
  app,
  page,
}) => {
  const remaining = signedOut();
  remaining.accounts.shift();
  await chooseAccount(app);
  await page.route("**/auth/accounts", (route) =>
    route.fulfill({ json: remaining }),
  );
  await page.route("**/auth/accounts/remove", (route) => {
    expect(route.request().postDataJSON()).toEqual({
      account_id: app.identity.active_account,
    });
    return route.fulfill({ status: 204 });
  });
  await app.snapshot();
  await app.button("Sign out of River").click();
  await expect(page).toHaveURL(home);
  await expect(
    page.getByRole("heading", { name: "Choose an account" }),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: /Studio/ })).toBeEnabled();
  await expect(page.getByRole("button", { name: /River/ })).toHaveCount(0);
});

test("returning from a successful sign-in notifies the other tab once and preserves workspace filters", async ({
  app,
  page,
}) => {
  const peer = await page.context().newPage();
  await peer.route(home + "peer", (route) =>
    route.fulfill({ body: "Signed in", contentType: "text/html" }),
  );
  try {
    await peer.goto(home + "peer");
    await peer.evaluate(() => {
      const session = new BroadcastChannel("ai-gateway-session");
      session.onmessage = ({ data }) => document.body.append(" " + data);
    });
    await app.account("workspaces?account=connected&view=all");
    await expect(
      page.getByText("Account connected.", { exact: true }),
    ).toBeVisible();
    await expect(page).toHaveURL(/\/account\/workspaces\?view=all$/);
    await expect(peer.locator("body")).toHaveText("Signed in changed");
    await app.snapshot();
    await page.reload();
    await expect(app.button("Switch account")).toBeVisible();
    await expect(page.getByText("Account connected.")).toHaveCount(0);
    await expect(peer.locator("body")).toHaveText("Signed in changed");
  } finally {
    await peer.close();
  }
});

test("the directory sorts monthly spend and shows the single month budget only", async ({
  app,
  page,
}) => {
  const alternate = "32".repeat(16);
  app.identity.workspaces.push({
    ...app.identity.workspaces[0],
    id: alternate,
    name: "Personal",
    is_default: false,
  });
  const monthly = budget({ period: "month" });
  await page.route("**/api/account/costs/budgets", (route) =>
    route.fulfill({
      json: budgets(true, [
        monthly,
        budget({
          id: "quarter",
          period: "month",
          period_count: 3,
          available: "37",
        }),
        budget({ id: "daily", subject: alternate, available: "41" }),
      ]),
    }),
  );
  const spend = costReport();
  spend.groups[0].id = app.data.owner;
  spend.groups[0].name = "Studio";
  spend.groups[0].current.known = "6";
  await page.route("**/api/account/costs?*", (route) =>
    route.fulfill({ json: spend }),
  );
  await app.account("workspaces");
  const table = page.getByRole("table", { name: "workspaces" });
  const rows = table.getByRole("row");
  await expect(rows.filter({ hasText: "Studio" })).toContainText(
    "$12.00 remaining",
  );
  await expect(
    page.getByRole("link", { name: "Studio costs this month" }),
  ).toHaveText("$6.00");
  await expect(rows.filter({ hasText: "Personal" })).toContainText("No calls");
  await expect(rows.filter({ hasText: "Personal" })).not.toContainText(
    "remaining",
  );
  const sort = table
    .getByRole("columnheader", { name: "Spend · month" })
    .getByRole("button");
  await sort.click();
  await expect(rows.nth(1)).toContainText("Studio");
  await sort.click();
  await expect(rows.nth(1)).toContainText("Personal");
});

test("an unmetered request shows activity without inventing spend or token counts", async ({
  app,
  page,
}) => {
  await page.route("**/api/account/activity?*", (route) =>
    route.fulfill({ json: unmeteredActivity() }),
  );
  await app.account("activity");
  await expect(page.getByText("No token counts were reported.")).toBeVisible();
  await expect(
    page.getByText("No token counts reported", { exact: true }),
  ).toHaveCount(3);
  await app.button("API spend").click();
  await expect(
    page.getByText("No price estimates are available for these calls."),
  ).toBeVisible();
  await expect(
    page.getByText("No spend recorded", { exact: true }),
  ).toHaveCount(3);
  await app.button("Requests").click();
  for (const name of ["Nightly", "Studio", "Chat"]) {
    const row = page
      .getByRole("listitem")
      .filter({ has: page.getByRole("link", { name, exact: true }) });
    await expect(row).toContainText("1");
  }
  await expect(page.getByText("No spend recorded")).toHaveCount(0);
});

test("the profile distinguishes never used tokens when sorting by last use", async ({
  app,
  page,
}) => {
  await page.route("**/api/account/activity?*", (route) =>
    route.fulfill({ json: unmeteredActivity() }),
  );
  const nightly = accountToken("Nightly", "aa".repeat(16), app.data.owner);
  const backup = accountToken("Backup", "bb".repeat(16), app.data.owner);
  nightly.last_used = Math.floor(Date.now() / 1000) - 60;
  await page.route("**/api/account/tokens", (route) =>
    route.fulfill({ json: [backup, nightly] }),
  );
  await app.account("profile");
  const table = page.getByRole("table", { name: "API tokens" });
  const rows = table.getByRole("row");
  await expect(rows.filter({ hasText: "Backup" })).toContainText("Never");
  const sort = table
    .getByRole("columnheader", { name: "Last used" })
    .getByRole("button");
  await sort.click();
  await expect(rows.nth(1)).toContainText("Nightly");
  await sort.click();
  await expect(rows.nth(1)).toContainText("Backup");
});
