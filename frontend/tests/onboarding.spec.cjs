const { test, expect } = require("./screen.cjs");
const {
  onboarding,
  invitationPreview,
  firstWorkspace,
  error,
} = require("./app-data.ts");

const origin = "https://router.invalid";
const start = origin + "/onboarding";
const session = "**/api/onboarding";
const accept = "**/api/account/invitations/accept";
const invitation = "d".repeat(32);
const link = start + "?invitation=" + invitation;

function state(route) {
  expect(route.request().method()).toBe("GET");
  return route.fulfill({ json: onboarding });
}

function checkBinding(route) {
  const headers = route.request().headers();
  expect(headers["x-csrf-token"]).toBe(onboarding.csrf_token);
  expect(headers["x-workspace-id"]).toBeUndefined();
  expect(headers["x-account-id"]).toBeUndefined();
}

function failure(status) {
  return { status, json: error("Request failed.") };
}

test("restoring sign-in or onboarding from history rechecks the browser session", async ({
  app,
  page,
}) => {
  const restore = () =>
    page.evaluate(() =>
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
      ),
    );
  await page.goto(origin);
  await expect(app.button("Sign in")).toBeEnabled();

  // The page server routes an authenticated visitor before serving the form.
  await page.route(
    origin + "/",
    (route) => route.fulfill({ status: 303, headers: { location: start } }),
    { times: 1 },
  );
  await page.route(session, state);
  await restore();
  await expect(page).toHaveURL(start);
  await expect(app.button("Create organization")).toBeVisible();

  // Do not resume a stale organization form after the session ended.
  await page.route(session, (route) => route.fulfill(failure(401)));
  await restore();
  await expect(page).toHaveURL(origin + "/");
  await expect(app.button("Sign in")).toBeEnabled();
  await expect(app.button("Create organization")).toHaveCount(0);
});

async function shot(page, name) {
  if (process.env.BROWSER_ARTIFACTS)
    await page.screenshot({
      path: process.env.BROWSER_ARTIFACTS + "/onboarding-" + name + ".png",
      animations: "disabled",
      fullPage: true,
    });
}

for (const [width, height] of [
  [1440, 900],
  [768, 1024],
  [390, 844],
  [320, 568],
]) {
  test(
    "first organization is a standalone form at " + width,
    async ({ app, page }) => {
      await page.setViewportSize({ width, height });
      await page.route(session, state);
      await page.goto(start);
      await expect(
        page.getByRole("heading", {
          level: 1,
          name: "Create your organization",
        }),
      ).toBeVisible();
      await expect(page.locator("header, footer, nav, aside, a")).toHaveCount(
        0,
      );
      const name = page.getByLabel("Organization name", { exact: true });
      const create = app.button("Create organization");
      await expect(name).toHaveValue("");
      await expect(page.getByRole("textbox")).toHaveCount(1);
      await expect(create).toBeDisabled();
      await expect(page.getByRole("checkbox")).toHaveCount(0);
      const form = await page.getByRole("form").boundingBox();
      expect(Math.abs(form.x + form.width / 2 - width / 2)).toBeLessThan(2);
      const progress = page.getByRole("list", { name: "Workspace setup" });
      await expect(progress.getByRole("listitem")).toHaveCount(2);
      await expect(progress.locator('[aria-current="step"]')).toContainText(
        "1Organization",
      );
      expect((await progress.boundingBox()).y).toBeLessThan(100);
      expect(
        await progress
          .getByText("Organization", { exact: true })
          .evaluate((el) => {
            const range = document.createRange();
            range.selectNodeContents(el);
            return range.getClientRects().length;
          }),
      ).toBe(1);
      await expect(app.button("Sign out")).toBeInViewport({ ratio: 1 });
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBe(width);
      await shot(page, width);
      await name.focus();
      await page.keyboard.type("   ");
      await expect(create).toBeDisabled();
      await name.fill("Studio");
      await expect(create).toBeEnabled();
      await page.keyboard.press("Tab");
      await expect(create).toBeFocused();
    },
  );
}

test("creation handles a failed save, keeps the organization name and opens the new workspace once", async ({
  app,
  page,
}) => {
  let saves = 0;
  const pending = Promise.withResolvers();
  await page.route(session, async (route) => {
    if (route.request().method() === "GET") return state(route);
    checkBinding(route);
    expect(route.request().postDataJSON()).toEqual({
      name: "Studio team",
    });
    if (++saves === 1) return route.fulfill(failure(500));
    await pending.promise;
    return route.fulfill({ status: 201, json: firstWorkspace });
  });
  app.setRole("owner");
  app.data.answered = false;
  app.data.subscriptions = [];
  await page.goto(start);
  const name = page.getByLabel("Organization name", { exact: true });
  await name.fill(" Studio team ");
  await name.press("Enter");
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    /try again/i,
  );
  await expect(name).toHaveValue(" Studio team ");
  await app.button("Create organization").click();
  await expect(app.button("Creating…")).toBeDisabled();
  await expect(app.button("Join with a code")).toBeDisabled();
  pending.resolve();
  await expect(page).toHaveURL(
    origin +
      "/o/" +
      firstWorkspace.account_id +
      "/w/" +
      firstWorkspace.workspace_id +
      "/setup",
  );
  await expect(
    page.getByRole("heading", { name: "Choose a provider", exact: true }),
  ).toBeVisible();
  await expect(page.locator('[aria-current="step"]')).toContainText(
    "2Provider",
  );
  await expect(page.getByRole("listitem").first()).toContainText("Done");
  expect(saves).toBe(2);
});

test("a single-use code works without an organization or a stale account selection", async ({
  app,
  page,
}) => {
  await page.addInitScript(() =>
    sessionStorage.setItem("ai-gateway-account", "c".repeat(32)),
  );
  app.setRole("member");
  await page.route(session, state);
  await page.route(accept, (route) => {
    checkBinding(route);
    const data = route.request().postDataJSON();
    if (data.token === "used") return route.fulfill(failure(404));
    expect(data).toEqual({ token: "new-code" });
    return route.fulfill({ json: app.identity.account });
  });
  await page.goto(start);
  await app.button("Join with a code").click();
  const code = page.getByLabel("Invitation code");
  await expect(code).toBeFocused();
  await shot(page, "code");
  await expect(app.button("Join organization")).toBeDisabled();
  await code.fill("used");
  await app.button("Join organization").click();
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    /invalid|expired/,
  );
  await code.fill(" new-code ");
  await code.press("Enter");
  await expect(page).toHaveURL(
    origin + "/o/" + firstWorkspace.account_id + "/workspaces",
  );
  await expect(
    page.getByRole("link", { name: "Studio", exact: true }),
  ).toBeVisible();
});

test("invitation previews need confirmation and can recover from a failed request", async ({
  app,
  page,
}) => {
  app.setRole("member");
  let loads = 0,
    joins = 0;
  await page.route(session, state);
  await page.route("**/api/account/invitations/" + invitation, (route) => {
    checkBinding(route);
    return route.fulfill(
      ++loads === 1 ? failure(500) : { json: invitationPreview },
    );
  });
  await page.route(accept, (route) => {
    checkBinding(route);
    expect(route.request().postDataJSON()).toEqual({
      invitation_id: invitation,
    });
    return route.fulfill(
      ++joins === 1 ? failure(403) : { json: app.identity.account },
    );
  });
  await page.goto(link);
  await app.button("Try again").click();
  await expect(
    page.getByText(invitationPreview.name, { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("Member", { exact: true })).toBeVisible();
  expect(joins).toBe(0);
  await shot(page, "review");
  await app.button("Join organization").click();
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    /email/,
  );
  await app.button("Join organization").click();
  await expect(page).toHaveURL(
    origin + "/o/" + firstWorkspace.account_id + "/workspaces",
  );
});

test("an unavailable invitation can be dismissed without granting access", async ({
  app,
  page,
}) => {
  await page.route(session, state);
  await page.route("**/api/account/invitations/" + invitation, (route) =>
    route.fulfill(failure(404)),
  );
  await page.goto(link);
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    /unavailable/,
  );
  await expect(app.button("Join organization")).toHaveCount(0);
  await app.button("Create an organization").click();
  await expect(page).toHaveURL(start);
  await expect(
    page.getByLabel("Organization name", { exact: true }),
  ).toBeVisible();
  await app.button("Join with a code").click();
  await app.button("Create an organization").click();
  await expect(
    page.getByLabel("Organization name", { exact: true }),
  ).toBeFocused();
});

test("session errors allow retry and sign out without entering an account", async ({
  app,
  page,
}) => {
  let attempts = 0;
  await page.route(session, (route) =>
    ++attempts === 1 ? route.fulfill(failure(500)) : state(route),
  );
  await page.route("**/auth/logout", (route) => {
    checkBinding(route);
    return route.fulfill({ status: 204 });
  });
  await page.goto(start);
  await expect(page.getByRole("main").getByRole("alert")).toBeVisible();
  await app.button("Try again").click();
  await expect(page.getByText(onboarding.email, { exact: true })).toBeVisible();
  await app.button("Sign out").click();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
});

test("an expired session keeps only the public invitation on return to sign-in", async ({
  app,
  page,
}) => {
  await page.route(session, (route) => route.fulfill(failure(401)));
  await page.goto(link + "&token=test");
  await expect(page).toHaveURL(origin + "/?invitation=" + invitation);
  await expect(
    page.getByRole("link", { name: "Create account" }),
  ).toBeVisible();
});

for (const method of ["GET", "POST"]) {
  test(
    "an organization created in another tab closes setup on " + method,
    async ({ app, page }) => {
      await page.route(session, (route) =>
        route.request().method() === method
          ? route.fulfill(failure(409))
          : state(route),
      );
      await page.goto(start);
      if (method === "POST") {
        await page
          .getByLabel("Organization name", { exact: true })
          .fill("Duplicate");
        await app.button("Create organization").click();
      }
      await expect(page).toHaveURL(origin + "/");
    },
  );
}

test("switching to the invited email keeps the link through sign-out", async ({
  app,
  page,
}) => {
  await page.route(session, state);
  await page.route("**/api/account/invitations/" + invitation, (route) =>
    route.fulfill(failure(404)),
  );
  await page.route("**/auth/logout", (route) => route.fulfill({ status: 204 }));
  await page.goto(link);
  await expect(page.getByText(/different verified email/)).toBeVisible();
  await app.button("Sign out").click();
  await expect(page).toHaveURL(origin + "/?invitation=" + invitation);
  await expect(
    page.getByRole("link", { name: "Create account" }),
  ).toHaveAttribute("href", "/register?invitation=" + invitation);
});

test("a tab that loses its last membership returns to the form", async ({
  app,
  page,
}) => {
  await page.route(session, state);
  await page.route("**/api/account", (route) =>
    route.fulfill({
      ...failure(403),
      headers: { "X-Organization-Required": "true" },
    }),
  );
  await app.account("workspaces");
  await expect(page).toHaveURL(start);
  await expect(
    page.getByLabel("Organization name", { exact: true }),
  ).toBeVisible();
  await expect(page.getByRole("navigation")).toHaveCount(0);
});

test("an invitation that expires during review cannot be submitted again", async ({
  app,
  page,
}) => {
  await page.route(session, state);
  await page.route("**/api/account/invitations/" + invitation, (route) =>
    route.fulfill({ json: invitationPreview }),
  );
  await page.route(accept, (route) => route.fulfill(failure(404)));
  await page.goto(link);
  await app.button("Join organization").click();
  await expect(page.getByRole("form").getByRole("alert")).toContainText(
    /expired/,
  );
  await expect(app.button("Join organization")).toHaveCount(0);
  await app.button("Create an organization").click();
  await expect(
    page.getByLabel("Organization name", { exact: true }),
  ).toBeVisible();
});

test("unfinished session and save errors keep the organization form isolated", async ({
  app,
  page,
}) => {
  const opened = Promise.withResolvers();
  const responses = [422, 429, 403, 401];
  await page.route(session, async (route) => {
    if (route.request().method() === "GET") {
      await opened.promise;
      return state(route);
    }
    return route.fulfill(failure(responses.shift()));
  });
  await page.goto(start);
  await expect(
    page.getByRole("status").filter({ hasText: "Loading your account" }),
  ).toBeVisible();
  await expect(page.getByRole("form")).toHaveCount(0);
  opened.resolve();
  const name = page.getByLabel("Organization name", { exact: true });
  await name.fill("My team");
  for (const issue of [/organization name/i, /wait/i, /sign-in/i]) {
    await app.button("Create organization").click();
    await expect(page.getByRole("form").getByRole("alert")).toContainText(
      issue,
    );
    await expect(name).toHaveValue("My team");
    await expect(page).toHaveURL(start);
  }
  await app.button("Create organization").click();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
});

test("long invitation and sign-in details stay readable at 200% text size", async ({
  app,
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  const email = "r".repeat(64) + "@example.test";
  const name = "Organization".repeat(6);
  await page.route(session, (route) =>
    route.fulfill({ json: { ...onboarding, email } }),
  );
  await page.route("**/api/account/invitations/" + invitation, (route) =>
    route.fulfill({ json: { ...invitationPreview, name } }),
  );
  await page.goto(link);
  await page.addStyleTag({ content: ":root { font-size: 200%; }" });
  await expect(page.getByText(name, { exact: true })).toBeVisible();
  await expect(page.getByText(email, { exact: true })).toBeVisible();
  await app.button("Sign out").scrollIntoViewIfNeeded();
  await expect(app.button("Sign out")).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
});
