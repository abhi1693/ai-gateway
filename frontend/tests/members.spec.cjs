const { test, expect } = require("./screen.cjs");
const {
  error,
  personal,
  historyPage,
  invitationPreview,
  onboarding,
} = require("./app-data.ts");

const now = Math.floor(Date.now() / 1000);
const acme = { ...personal, id: "c".repeat(32), name: "Acme", own: false };
const root = "**/api/accounts";
const person = (id, name, role, more) => ({
  id: id.repeat(32),
  name,
  email: null,
  role,
  created: now,
  is_self: false,
  is_holder: false,
  ...more,
});
const invitation = {
  id: "9".repeat(32),
  role: "member",
  email: "new@example.test",
  created: now,
  expires: now + 7 * 86400,
};

async function team(app, page, role = "owner") {
  app.data.role = role;
  const account = { ...acme, role };
  Object.assign(app.identity, { account, accounts: [personal, account] });
  const state = {
    members: [
      person("1", "River", role, { is_self: true }),
      person("2", "Sky", "owner"),
      person("4", "Jo", "billing"),
      person("3", "Ash", "member", { email: "ash@example.test" }),
    ],
    invitations: [invitation],
  };
  await page.route(`${root}/${acme.id}/members`, (route) =>
    route.fulfill({ json: state.members }),
  );
  await page.route(`${root}/${acme.id}/invitations`, (route) =>
    route.fulfill({ json: state.invitations }),
  );
  return state;
}

// Their own account, shared with nobody.
const alone = (page) =>
  page.route(`${root}/${personal.id}/*`, (route) =>
    route.fulfill({
      json: route.request().url().endsWith("/members")
        ? [person("1", "River", "owner", { is_self: true, is_holder: true })]
        : [],
    }),
  );

const scope = (page) =>
  page
    .getByRole("navigation", { name: "Current organization and workspace" })
    .locator(".scope-name");

test("the header shows the account, then the workspace inside it", async ({
  app,
  page,
}) => {
  await app.account("workspaces");
  // A single organization still offers creation and joining.
  await expect(scope(page)).toHaveText(["River"]);
  await expect(app.button("Organization menu")).toBeVisible();
  await expect(app.button("Switch workspace")).toHaveCount(0);
  await app.open("/tokens");
  await expect(scope(page)).toHaveText(["River", "Studio"]);
  await expect(app.button("Switch workspace")).toBeVisible();
  await scope(page).first().click();
  await expect(page).toHaveURL(/\/o\/[a-f0-9]{32}\/workspaces$/);
});

test("switching accounts stays with this tab", async ({ app, page }) => {
  const scopes = [];
  page.on("request", (request) => {
    if (request.url().endsWith("/api/account"))
      scopes.push(request.headers()["x-account-id"]);
  });
  app.identity.accounts = [personal, acme];
  await app.account("workspaces");
  const trigger = app.button("Organization menu");
  await trigger.click();
  await expect(page.getByRole("link", { name: "River Yours" })).toHaveAttribute(
    "aria-current",
    "true",
  );
  await page.keyboard.press("Escape");
  await expect(trigger).toBeFocused();
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await trigger.click();
  await team(app, page);
  await app.snapshot();
  await page.getByRole("link", { name: "Acme", exact: true }).click();
  await expect(scope(page)).toHaveText(["Acme"]);
  // Later pages in this tab stay with the choice.
  await app.account("members");
  await expect(scope(page)).toHaveText(["Acme"]);
  expect(scopes[0]).toBe(personal.id);
  expect(scopes.at(-1)).toBe(acme.id);
});

test("an organization can be renamed from Settings", async ({ app, page }) => {
  await team(app, page);
  await app.account("members");
  await expect(app.button("Invite people")).toBeVisible();
  await expect(app.button("Rename organization")).toHaveCount(0);
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await expect(page).toHaveURL(
    "https://router.invalid" + app.root + "/settings",
  );
  await expect(
    page.getByRole("heading", { name: "Organization settings" }),
  ).toBeVisible();
  await expect(
    page.getByRole("main").getByRole("link", { name: "Settings", exact: true }),
  ).toHaveCount(0);
  await expect(app.button("Copy Organization ID")).toBeVisible();
  await app.button("Rename organization").click();
  await expect(page).toHaveURL("https://router.invalid" + app.root + "/edit");
  await page.reload();
  const name = page.getByLabel("Organization name", { exact: true });
  await expect(name).toHaveValue("Acme");
  await name.fill(" ");
  await expect(app.button("Save changes")).toBeDisabled();
  await name.fill("Acme Labs");
  const path = `${root}/${acme.id}`;
  await page.route(path, (route) =>
    route.fulfill({ status: 500, json: error("Unavailable") }),
  );
  await app.button("Save changes").click();
  await expect(app.error("Unavailable")).toBeVisible();
  await expect(name).toHaveValue("Acme Labs");
  await page.route(path, (route) => {
    expect(route.request().postDataJSON()).toEqual({ name: "Acme Labs" });
    app.identity.account.name = "Acme Labs";
    return route.fulfill({ json: app.identity.account });
  });
  await app.button("Save changes").click();
  await expect(page).toHaveURL(
    "https://router.invalid" + app.root + "/settings",
  );
  await expect(scope(page)).toHaveText(["Acme Labs"]);
});

test("personal workspaces are private and creating an organization opens its own member directory", async ({
  app,
  page,
}) => {
  await alone(page);
  await app.account("members");
  const row = page.getByRole("row").filter({ hasText: "Personal" });
  await expect(row).toContainText("River");
  await expect(row.getByRole("combobox")).toHaveCount(0);
  await expect(row.getByRole("button")).toHaveCount(0);
  await expect(app.button("Leave River")).toHaveCount(0);
  await expect(app.button("Invite people")).toHaveCount(0);
  await expect(app.button("Create organization")).toHaveCount(0);
  await app.button("Organization menu").click();
  await page.getByRole("link", { name: "Create organization" }).click();
  await expect(page).toHaveURL("https://router.invalid/o/add");
  await page.reload();
  const dialog = page.getByRole("dialog");
  const name = dialog.getByLabel("Organization name");
  await expect(name).toBeFocused();
  await name.fill("   ");
  const save = dialog.getByRole("button", { name: "Create organization" });
  await expect(save).toBeDisabled();
  await name.fill("Acme");
  await page.route(root, (route) =>
    route.fulfill({ status: 500, json: error("Unavailable") }),
  );
  await save.click();
  await expect(app.error("Unavailable")).toBeVisible();
  await expect(name).toHaveValue("Acme");
  await page.route(root, (route) => {
    expect(route.request().method()).toBe("POST");
    expect(route.request().headers()["x-csrf-token"]).toBe(
      app.identity.csrf_token,
    );
    expect(route.request().postDataJSON()).toEqual({ name: "Acme" });
    app.identity.accounts = [personal, acme];
    app.identity.account = acme;
    return route.fulfill({ status: 201, json: acme });
  });
  await team(app, page);
  await save.click();
  await expect(page).toHaveURL(new RegExp("/o/" + acme.id + "/members$"));
  await expect(app.button("Invite people")).toBeVisible();
});

test("a sole owner can hand over ownership before leaving", async ({
  app,
  page,
}) => {
  const state = await team(app, page);
  state.members[1].role = "admin";
  await app.account("members");
  await expect(page.getByText("ash@example.test")).toBeVisible();
  await expect(app.button("Leave Acme")).toHaveCount(0);
  const start = app.button("Transfer ownership to Ash");
  await expect(start).toBeVisible();
  await start.click();
  await expect(page.getByRole("dialog")).toContainText("admin");
  await page.keyboard.press("Escape");
  await expect(start).toBeFocused();
  await start.click();
  await page.route(`${root}/${acme.id}/transfer`, (route) => {
    expect(route.request().postDataJSON()).toEqual({
      member_id: state.members[3].id,
    });
    app.identity.account.role = "admin";
    state.members[0].role = "admin";
    state.members[3].role = "owner";
    return route.fulfill({ status: 204 });
  });
  await app.button("Transfer ownership").click();
  await expect(app.button("Leave Acme")).toBeVisible();
  await expect(start).toHaveCount(0);
  await expect(app.button("Remove Ash")).toHaveCount(0);
});

test("managers can page through audit history and recover from a failed read", async ({
  app,
  page,
}) => {
  await team(app, page, "admin");
  await app.account("members");
  const link = page.getByRole("link", { name: "Audit history" });
  await expect(link).toBeVisible();
  const audit = `${root}/${acme.id}/audit*`;
  const pending = Promise.withResolvers();
  await page.route(audit, async (route) => {
    await pending.promise;
    await route.fulfill({ status: 500, json: error("History unavailable") });
  });
  await link.click();
  await expect(
    page.getByRole("status").filter({ hasText: "Loading audit history" }),
  ).toBeVisible();
  pending.resolve();
  await expect(app.button("Try again")).toBeVisible();
  await page.route(audit, (route) => {
    const before = new URL(route.request().url()).searchParams.get("before");
    if (before) expect(before).toBe("2".repeat(32));
    return route.fulfill({ json: historyPage(!!before) });
  });
  await app.button("Try again").click();
  const row = page.getByRole("row").filter({ hasText: "Sky" });
  await expect(row).toContainText("River");
  await expect(row).toContainText("Member");
  await expect(row).toContainText("Admin");
  await app.button("Older events").click();
  await expect(page.getByText("Research", { exact: true })).toBeVisible();
  await expect(app.button("Older events")).toBeDisabled();
  await app.button("Newer events").click();
  await expect(row).toBeVisible();
});

test("limited roles cannot open audit history from a saved address", async ({
  app,
  page,
}) => {
  await team(app, page, "member");
  await app.account("audit");
  await expect(page.getByText(/Only owners and admins/)).toBeVisible();
  await expect(page.getByRole("link", { name: "Audit history" })).toHaveCount(
    0,
  );
});

test("an invalid invitation code can be corrected", async ({ app, page }) => {
  await alone(page);
  await app.account("workspaces");
  await app.button("Organization menu").click();
  await page.getByRole("link", { name: "Join with a code" }).click();
  await expect(page).toHaveURL("https://router.invalid/o/join");
  await page.route("**/api/account/invitations/accept", (route) =>
    route.fulfill({
      status: 404,
      json: error("This invitation is invalid or has expired."),
    }),
  );
  await page.getByLabel("Invitation code").fill(" wrong ");
  await app.button("Join organization").click();
  await expect(app.error("invalid or has expired")).toBeVisible();
  await page.route("**/api/account/invitations/accept", (route) => {
    expect(route.request().postDataJSON()).toEqual({ token: "right" });
    return route.fulfill({ json: acme });
  });
  await team(app, page);
  await app.snapshot();
  await page.getByLabel("Invitation code").fill("right");
  await app.button("Join organization").click();
  await expect(page).toHaveURL(new RegExp("/o/" + acme.id + "/workspaces$"));
});

test("an owner invites, changes roles and removes people", async ({
  app,
  page,
}) => {
  const state = await team(app, page);
  await app.account("members");
  const row = (name) => page.getByRole("row").filter({ hasText: name });
  await expect(row("Ash")).toContainText("ash@example.test");
  await expect(row("River")).toContainText("You");
  // Their own role stays read-only, so nobody demotes themselves by accident.
  await expect(row("River").getByRole("combobox")).toHaveCount(0);

  const member = `${root}/${acme.id}/members/${"3".repeat(32)}`;
  await page.route(member, (route) => {
    expect(route.request().postDataJSON()).toEqual({ role: "admin" });
    state.members[3] = { ...state.members[3], role: "admin" };
    return route.fulfill({ json: state.members[3] });
  });
  await page.getByRole("combobox", { name: "Role for Ash" }).click();
  await page.getByRole("option", { name: "Admin", exact: true }).click();
  await expect(
    page.getByRole("combobox", { name: "Role for Ash" }),
  ).toHaveValue("Admin");

  await page.route(member, (route) => {
    expect(route.request().method()).toBe("DELETE");
    state.members.pop();
    return route.fulfill({ status: 204 });
  });
  await app.button("Remove Ash").click();
  await expect(page.getByRole("dialog")).toContainText(
    "API tokens belong to the workspace and keep working",
  );
  await app.button("Remove").click();
  await expect(row("Ash")).toHaveCount(0);

  await page.route(`${root}/${acme.id}/invitations`, (route) => {
    if (route.request().method() === "GET")
      return route.fulfill({ json: state.invitations });
    expect(route.request().postDataJSON()).toEqual({
      role: "member",
      email: null,
    });
    const made = { ...invitation, id: "8".repeat(32), email: null };
    state.invitations.push(made);
    return route.fulfill({ status: 201, json: { ...made, token: "one-time" } });
  });
  await app.button("Invite people").click();
  await expect(page).toHaveURL(
    "https://router.invalid" + app.root + "/members/add",
  );
  await app.button("Create invitation").click();
  await expect(page.getByLabel("Invitation code")).toHaveValue("one-time");
  await app.button("Done").click();
  await expect(row("Anyone with the code")).toBeVisible();
  expect(await page.content()).not.toContain("one-time");

  await page.route(
    `${root}/${acme.id}/invitations/${invitation.id}`,
    (route) => {
      state.invitations.shift();
      return route.fulfill({ status: 204 });
    },
  );
  await app.button("Revoke invitation for new@example.test").click();
  await app.button("Revoke").click();
  await expect(row("new@example.test")).toHaveCount(0);
});

test("a refused role change restores the current role", async ({
  app,
  page,
}) => {
  await team(app, page);
  await app.account("members");
  await page.route(`${root}/${acme.id}/members/*`, (route) =>
    route.fulfill({
      status: 409,
      json: error("Role unavailable."),
    }),
  );
  const role = page.getByRole("combobox", { name: "Role for Sky" });
  await role.click();
  await page.getByRole("option", { name: "Billing", exact: true }).click();
  await expect(app.error("Role unavailable")).toBeVisible();
  await expect(role).toHaveValue("Owner");
});

test("an admin manages members but not owners", async ({ app, page }) => {
  await team(app, page, "admin");
  await app.account("members");
  await expect(
    page.getByRole("combobox", { name: "Role for Ash" }),
  ).toBeVisible();
  await expect(
    page.getByRole("combobox", { name: "Role for Sky" }),
  ).toHaveCount(0);
  await expect(app.button("Remove Sky")).toHaveCount(0);
  await app.button("Invite people").click();
  await page.getByRole("combobox", { name: "Role" }).last().click();
  await expect(page.getByRole("option")).toHaveText(["Member", "Billing"]);
});

test("a member sees the team without management controls and can leave", async ({
  app,
  page,
}) => {
  await team(app, page, "member");
  await app.account("members");
  await expect(page.getByText("View workspaces and use")).toBeVisible();
  await expect(page.getByText("Pending invitations")).toHaveCount(0);
  await expect(app.button("Invite people")).toHaveCount(0);
  await expect(app.button("Remove Ash")).toHaveCount(0);
  await page.route(`${root}/${acme.id}/members/*`, (route) => {
    app.identity.account = personal;
    return route.fulfill({ status: 204 });
  });
  await alone(page);
  await app.button("Leave Acme").click();
  await app.snapshot();
  await app.button("Leave").click();
  await expect(page).toHaveURL(/\/o\/[a-f0-9]{32}\/workspaces$/);
  await expect(scope(page)).toHaveText(["River"]);
});

test("leaving the last organization goes directly to onboarding", async ({
  app,
  page,
}) => {
  await team(app, page, "member");
  app.identity.accounts = [app.identity.account];
  await app.account("members", acme.id);
  await app.button("Leave Acme").click();
  const requests = [];
  await page.route(`${root}/${acme.id}/members/*`, (route) =>
    route.fulfill({ status: 204 }),
  );
  await page.route("**/api/account", (route) => {
    requests.push(route.request().url());
    return route.fulfill({
      status: 403,
      headers: { "X-Organization-Required": "true" },
      json: error("Organization required"),
    });
  });
  await page.route("**/api/onboarding", (route) =>
    route.fulfill({ json: onboarding }),
  );
  await app.button("Leave").click();
  await expect(page).toHaveURL(/\/onboarding$/);
  await expect(
    page.getByRole("heading", { name: "Create your organization" }),
  ).toBeVisible();
  expect(requests).toEqual([]);
});

test("leaving from a team link clears the selected account before refreshing", async ({
  app,
  page,
}) => {
  await team(app, page, "member");
  await app.account("members", acme.id);
  await app.button("Leave Acme").click();
  const requested = [];
  await alone(page);
  await page.route(`${root}/${acme.id}/members/*`, (route) => {
    Object.assign(app.identity, { account: personal, accounts: [personal] });
    return route.fulfill({ status: 204 });
  });
  await page.route("**/api/account", (route) => {
    const id = route.request().headers()["x-account-id"];
    requested.push(id);
    if (id === acme.id)
      return route.fulfill({ status: 404, json: error("Account not found") });
    return route.fulfill({ json: app.identity });
  });
  await app.button("Leave").click();
  await expect(page).toHaveURL(/\/o\/[a-f0-9]{32}\/workspaces$/);
  await expect(scope(page)).toHaveText(["River"]);
  expect(requested).not.toContain(acme.id);
});

test("members cannot rename the organization via the menu or a direct URL", async ({
  app,
  page,
}) => {
  await team(app, page, "member");
  await app.account("members");
  await expect(scope(page)).toHaveText(["Acme"]);
  await expect(
    page.getByRole("link", { name: "Settings", exact: true }),
  ).toHaveCount(0);
  await app.button("Organization menu").click();
  await expect(
    page.getByRole("link", { name: "Create organization" }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Organization settings" }),
  ).toHaveCount(0);
  await app.account("edit");
  await expect(
    page.getByText("Only owners and admins can manage organization settings."),
  ).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("limited roles only see what they can use", async ({ app, page }) => {
  await team(app, page, "member");
  await app.account("workspaces");
  await expect(
    page.getByRole("link", { name: "Studio", exact: true }),
  ).toBeVisible();
  await expect(app.button("New workspace")).toHaveCount(0);
  await expect(app.button("Edit Studio")).toHaveCount(0);
  await app.open("/tokens");
  await expect(page.getByRole("link", { name: "Add token" })).toHaveCount(0);
  await app.button("Switch workspace").click();
  await expect(
    page.getByRole("link", { name: "Manage workspaces" }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "New workspace" })).toHaveCount(
    0,
  );
  await app.open("/tokens");
  await expect(
    page.getByText("Ask an owner or admin of Acme to make changes."),
  ).toBeVisible();

  await app.account("budgets");
  await expect(page.getByRole("heading", { name: "Budgets" })).toBeVisible();
  await expect(app.button("New budget")).toHaveCount(0);
  app.identity.account = { ...acme, role: "billing" };
  await app.account("workspaces");
  await expect(
    page
      .getByRole("navigation", { name: "Organization", exact: true })
      .getByRole("link"),
  ).toHaveText(["Workspaces", "Members", "Activity", "Budgets"]);
  await expect(page.getByText("Studio", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Studio" })).toHaveCount(0);
  await app.account("activity");
  await expect(app.button("Costs")).toBeVisible();
  await expect(app.button("Trends")).toHaveCount(0);
});

for (const [width, height] of [
  [320, 640],
  [390, 844],
  [1440, 900],
])
  test(`member management fits a ${width}px screen`, async ({ app, page }) => {
    await page.setViewportSize({ width, height });
    const state = await team(app, page);
    app.identity.account.name = "Acme " + "long ".repeat(12);
    state.members[3].name = "Unbroken".repeat(12);
    await app.account("members");
    await expect(page.getByText("new@example.test")).toBeVisible();
    const overflow = () =>
      page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    expect(await overflow()).toBeLessThanOrEqual(0);
    const shot = (name) =>
      process.env.BROWSER_ARTIFACTS &&
      page.screenshot({
        path: `${process.env.BROWSER_ARTIFACTS}/${name}-${width}.png`,
      });
    await shot("members");
    const dimensions = (name) =>
      app.button(name).evaluate((button) => {
        const style = getComputedStyle(button);
        return {
          height: button.offsetHeight,
          font: style.fontSize,
          padding: style.paddingInline,
        };
      });
    const invite = await dimensions("Invite people");
    await app.account("settings");
    await expect(app.button("Rename organization")).toBeVisible();
    expect(await overflow()).toBeLessThanOrEqual(0);
    await shot("settings");
    const rename = await dimensions("Rename organization");
    expect(invite).toEqual(rename);
    expect(rename.height).toBe(width <= 900 ? 44 : 36);
    await app.button("Organization menu").click();
    await expect(page.getByRole("link", { name: "River Yours" })).toBeVisible();
    expect(await overflow()).toBeLessThanOrEqual(0);
    await shot("switcher");
    app.identity.workspaces[0].name = "Studio " + "long ".repeat(12);
    await app.open("/tokens");
    await app.button("Organization menu").click();
    await expect(
      page.getByRole("link", { name: "Organization settings" }),
    ).toHaveAttribute("href", app.root + "/settings");
    await page.keyboard.press("Escape");
    await app.button("Switch workspace").click();
    await expect(page.getByLabel("Find workspace")).toBeInViewport();
    expect(await overflow()).toBeLessThanOrEqual(0);
    await shot("workspace-switcher");
  });

test("a verified invitation can be shared without a code in the link", async ({
  app,
  page,
}) => {
  await team(app, page);
  await app.account("members");
  await app.button("Invite people").click();
  const input = page.getByRole("dialog").getByLabel("Email (optional)");
  await input.fill("new@example.test");
  await page.route(`${root}/${acme.id}/invitations`, (route) => {
    if (route.request().method() === "GET")
      return route.fulfill({ json: [invitation] });
    expect(route.request().postDataJSON().email).toBe(invitation.email);
    return route.fulfill({
      status: 201,
      json: { ...invitation, token: "private-code" },
    });
  });
  await app.button("Create invitation").click();
  const link = page.getByLabel("Invitation link");
  await expect(link).toHaveValue(
    "https://router.invalid/?invitation=" + invitation.id,
  );
  const url = new URL(await link.inputValue());
  expect(await page.content()).not.toContain("private-code");
  await app.button("Done").click();
  const pending = Promise.withResolvers();
  await page.route(
    "**/api/account/invitations/" + invitation.id,
    async (route) => {
      await pending.promise;
      await route.fulfill({
        status: 404,
        json: error("Invitation unavailable"),
      });
    },
  );
  // The integrated session journey follows FastAPI's redirect to Members.
  await app.account("members" + url.search);
  await expect(
    page.getByRole("status").filter({ hasText: "Checking invitation" }),
  ).toBeVisible();
  await expect(app.button("Join organization")).toHaveCount(0);
  pending.resolve();
  await expect(page.getByText(/This invitation is unavailable/)).toBeVisible();
  await expect(page).toHaveURL(
    "https://router.invalid" + app.root + "/members" + url.search,
  );
  await expect(app.button("Join organization")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page).toHaveURL(
    "https://router.invalid" + app.root + "/members",
  );
});

for (const phase of ["wrong email", "expired session"]) {
  test(
    "invitation survives reauthentication after " + phase,
    async ({ page, app }) => {
      await alone(page);
      const wrong = phase === "wrong email";
      await page.route("**/api/account/invitations/" + invitation.id, (route) =>
        route.fulfill(
          wrong
            ? { status: 404, json: error("Invitation unavailable") }
            : { json: invitationPreview },
        ),
      );
      await page.route("**/auth/logout", (route) =>
        route.fulfill({ status: 204 }),
      );
      await page.route("**/api/account/invitations/accept", (route) =>
        route.fulfill({ status: 401, json: error("Sign in again") }),
      );
      await app.account("members?invitation=" + invitation.id);
      const dialog = page.getByRole("dialog");
      await dialog
        .getByRole("button", { name: wrong ? "Sign out" : "Join organization" })
        .click();
      await expect(page).toHaveURL(
        "https://router.invalid/?invitation=" + invitation.id,
      );
    },
  );
}

test("a failed invitation leaves the current account in place until a successful retry", async ({
  app,
  page,
}) => {
  await alone(page);
  const invited = {
    ...acme,
    name: invitationPreview.name,
    role: invitationPreview.role,
  };
  await page.route("**/api/account/invitations/" + invitation.id, (route) =>
    route.fulfill({ json: invitationPreview }),
  );
  let attempts = 0;
  await page.route("**/api/account/invitations/accept", (route) => {
    expect(route.request().postDataJSON()).toEqual({
      invitation_id: invitation.id,
    });
    expect(route.request().headers()["x-csrf-token"]).toBe(
      app.identity.csrf_token,
    );
    if (++attempts === 1)
      return route.fulfill({ status: 503, json: error("Please retry") });
    app.identity.accounts = [personal, invited];
    return route.fulfill({ json: invited });
  });
  await page.route("**/api/account", (route) => {
    const id = route.request().headers()["x-account-id"];
    const account =
      app.identity.accounts.find((entry) => entry.id === id) ?? personal;
    return route.fulfill({ json: { ...app.identity, account } });
  });

  await app.account("members?invitation=" + invitation.id);
  const dialog = page.getByRole("dialog", { name: "Organization invitation" });
  await expect(dialog).toContainText(invited.name);
  await expect(dialog).toContainText("Member");
  expect(attempts).toBe(0);
  await app.button("Join organization").click();
  await expect(app.error("Please retry")).toBeVisible();
  await expect(page).toHaveURL(
    "https://router.invalid" +
      app.root +
      "/members?invitation=" +
      invitation.id,
  );
  await expect(dialog).toBeVisible();
  await expect(app.button("Join organization")).toBeEnabled();
  await app.snapshot();
  await app.button("Join organization").click();
  await expect(page).toHaveURL(
    "https://router.invalid/o/" + invited.id + "/workspaces",
  );
  await expect(scope(page)).toHaveText([invited.name]);
  await app.button("Organization menu").click();
  await expect(page.getByRole("link", { name: "River Yours" })).toBeVisible();
});

test("audit history preserves exact names and handles empty results", async ({
  app,
  page,
}) => {
  await team(app, page);
  const audit = `${root}/${acme.id}/audit*`;
  const first = historyPage(false);
  first.next = null;
  Object.assign(first.items[0], {
    action: "account_renamed",
    label: null,
    before: "iOS team",
    after: "eBooks",
  });
  first.items.push({
    ...first.items[0],
    id: "8".repeat(32),
    action: "workspace_updated",
    workspace_id: app.data.owner,
    before: "eBay",
    after: "iOS app",
  });
  await page.route(audit, (route) => route.fulfill({ json: first }));
  await app.account("audit");
  await expect(
    page.getByText("iOS team → eBooks", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("eBay → iOS app", { exact: true })).toBeVisible();
  await app.snapshot();
  first.items = [];
  await page.reload();
  await expect(page.getByText("No changes recorded yet.")).toBeVisible();
  await expect(app.button("Older events")).toHaveCount(0);
});

for (const width of [320, 390, 1440])
  test(`audit history fits a ${width}px screen`, async ({ app, page }) => {
    await page.setViewportSize({ width, height: width > 400 ? 900 : 844 });
    await team(app, page);
    const data = historyPage(false);
    data.items[0].actor = "Administrator".repeat(9);
    data.items[0].label = "long".repeat(30);
    await page.route(`${root}/${acme.id}/audit*`, (route) =>
      route.fulfill({ json: data }),
    );
    await app.account("audit");
    await expect(page.getByText(data.items[0].actor)).toBeVisible();
    await expect(app.button("Older events")).toBeEnabled();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth - innerWidth,
      ),
    ).toBeLessThanOrEqual(0);
    if (process.env.BROWSER_ARTIFACTS)
      await page.screenshot({
        path: `${process.env.BROWSER_ARTIFACTS}/audit-${width}.png`,
      });
  });
