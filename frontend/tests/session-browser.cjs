// The external redirect goes only to the test server's synthetic OIDC consent page.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

async function secondPageStatus(ctx, url) {
  const response = await ctx.request.get(url);
  return response.status();
}

async function run({ origin }) {
  const browser = await chromium.launch({ headless: true, channel: "chrome" });
  try {
    const ctx = await browser.newContext({
      viewport: { width: 1440, height: 900 },
    });
    const errors = [];
    let person = "first";
    let registering = false;
    await ctx.route("**/*", async (r) => {
      const url = new URL(r.request().url());
      if (url.origin === origin) return r.continue();
      if (
        url.origin === "https://login.test" &&
        url.pathname === "/authorize"
      ) {
        assert.equal(
          url.searchParams.get("prompt"),
          registering ? "create" : "login",
        );
        registering = false;
        return r.fulfill({
          status: 302,
          headers: {
            location: origin + "/test/consent/" + person + url.search,
          },
        });
      }
      errors.push(url.host);
      return r.abort();
    });
    const p = await ctx.newPage();
    const coverage = await require("./coverage.cjs")(p, "session");
    ctx.setDefaultTimeout(8500);
    const action = (name) => p.getByRole("button", { name, exact: true });
    const workspace = (tab) =>
      tab.getByRole("link", { name: "Default workspace", exact: true });
    // No workspace or account pages before the first organization exists.
    const register = async () => {
      registering = true;
      await p.getByRole("link", { name: "Create account" }).click();
      await p.waitForURL(origin + "/onboarding");
      const name = p.getByLabel("Organization name", { exact: true });
      await name.waitFor();
      assert.equal(await name.inputValue(), "");
      assert.equal(await p.locator("header, nav, footer, aside").count(), 0);
      assert.equal(await secondPageStatus(ctx, origin + "/api/account"), 403);
      await p.goto(origin + "/o/" + "b".repeat(32) + "/workspaces");
      await p.waitForURL(origin + "/onboarding");
      await name.waitFor();
      await shot("onboarding");
      await name.fill(person + " organization");
      await action("Create organization").click();
      await p
        .getByRole("heading", { name: "Choose a provider", exact: true })
        .waitFor();
      const landing = new URL(p.url()).pathname;
      assert(landing.endsWith("/setup"));
      if (person === "first") {
        for (const [width, height] of [
          [1907, 898],
          [390, 844],
          [320, 640],
          [1440, 900],
        ]) {
          await p.setViewportSize({ width, height });
          await shot("first-provider-" + width);
        }
        await p
          .getByRole("searchbox", { name: "Search providers" })
          .fill("Ollama");
        await p.getByRole("link", { name: /Ollama/ }).click();
        await p.getByRole("heading", { name: "Connect Ollama" }).waitFor();
        assert.equal(new URL(p.url()).pathname, landing);
      }
      await p.goto(origin + "/");
      assert.equal(
        await workspace(p).getAttribute("href"),
        landing.replace(/setup$/, "overview"),
      );
    };
    const shot = async (name) => {
      await coverage?.snapshot();
      assert(
        await p.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth + 1,
        ),
      );
      if (process.env.BROWSER_ARTIFACTS)
        await p.screenshot({
          path: process.env.BROWSER_ARTIFACTS + "/" + name + ".png",
          animations: "disabled",
        });
    };
    p.on("pageerror", (e) => errors.push(e.message));
    await p.goto(origin);
    await p.getByRole("button", { name: "Sign in", disabled: false }).waitFor();
    assert.equal(await secondPageStatus(ctx, origin + "/api/account"), 401);
    const mark = p.locator(".poster .brand img");
    await mark.evaluate((img) => img.decode());
    const icon = await p.locator('link[rel="icon"]').getAttribute("href");
    assert.equal(await mark.getAttribute("src"), icon);
    await shot("sign-in");
    await register();
    assert.equal(await p.locator(".scope-mark img").getAttribute("src"), icon);
    const initial = await workspace(p).getAttribute("href");
    await p.getByRole("link", { name: "Audit history" }).click();
    await p.getByText("Organization created", { exact: true }).waitFor();
    await p.goto(origin + "/onboarding");
    await p.waitForURL(/\/o\/[a-f0-9]{32}\/workspaces$/);
    await workspace(p).waitFor();
    const secondTab = await ctx.newPage();
    await secondTab.goto(origin + initial);
    await secondTab
      .getByRole("heading", { name: "Overview", exact: true })
      .waitFor();
    assert.equal(await action("Organization menu").count(), 1);
    await shot("signed-in");
    // Ending the session here must also clear the other tab.
    await action("User menu").click();
    await action("Sign out").click();
    await p.waitForURL(origin + "/");
    await secondTab.waitForURL(origin + "/");
    assert.equal(await secondPageStatus(ctx, origin + "/api/account"), 401);
    await secondTab.close();
    // Keyboard focus requires an enabled button after hydration.
    const signIn = p.getByRole("button", {
      name: "Sign in",
      exact: true,
      disabled: false,
    });
    person = "cancel";
    await signIn.focus();
    await p.keyboard.press("Enter");
    await p
      .getByRole("form")
      .getByRole("alert")
      .filter({ hasText: /Sign-in was cancelled/i })
      .waitFor();
    assert.equal(await secondPageStatus(ctx, origin + "/api/account"), 401);
    person = "second";
    await signIn.click();
    await p.getByText(/No account found/).waitFor();
    await register();
    assert.notEqual(await workspace(p).getAttribute("href"), initial);
    await p.setViewportSize({ width: 390, height: 844 });
    await action("Open menu").click();
    const drawer = p.getByRole("dialog", { name: "Organization navigation" });
    await drawer.waitFor();
    assert.equal(
      await drawer.getByRole("button", { name: "Sign out" }).count(),
      0,
    );
    await action("Close menu").click();
    await action("User menu").click();
    await shot("signed-in-mobile");
    await action("Sign out").click();
    await signIn.waitFor();
    person = "first";
    await signIn.click();
    await workspace(p).waitFor();
    assert.equal(await workspace(p).getAttribute("href"), initial);
    // One person creates a separate organization, the other joins with a single-use code.
    const heading = (name) => p.getByRole("heading", { name, exact: true });
    const current = (name) =>
      p.locator(".scope-name").getByText(name, { exact: true });
    const leave = async (next) => {
      await action("User menu").click();
      await action("Sign out").click();
      await signIn.waitFor();
      person = next;
      await signIn.click();
      await workspace(p).waitFor();
    };
    await p.setViewportSize({ width: 1440, height: 900 });
    await p.getByRole("link", { name: "Members", exact: true }).click();
    await action("Invite people").waitFor();
    await action("Organization menu").click();
    await p.getByRole("link", { name: "Create organization" }).click();
    const dialog = p.getByRole("dialog");
    await dialog.getByLabel("Organization name").fill("Acme Studio");
    await dialog.getByRole("button", { name: "Create organization" }).click();
    await current("Acme Studio").waitFor();
    await p.getByRole("link", { name: "Settings", exact: true }).click();
    await heading("Organization settings").waitFor();
    await action("Rename organization").click();
    await dialog.getByLabel("Organization name").fill("Acme");
    await action("Save changes").click();
    await current("Acme").waitFor();
    await p.waitForURL("**/settings");
    await p.reload();
    await current("Acme").waitFor();
    await shot("organization-settings");
    await p.getByRole("link", { name: "Members", exact: true }).click();
    await action("Invite people").waitFor();
    await p.getByText("You", { exact: true }).waitFor();
    await p.getByText("No pending invitations.").waitFor();
    await shot("organization-members");
    await action("Invite people").click();
    await action("Create invitation").click();
    const code = await p.getByLabel("Invitation code").inputValue();
    await action("Done").click();
    await p.getByText("Anyone with the code", { exact: true }).waitFor();
    await action("Invite people").click();
    await dialog.getByLabel("Email (optional)").fill("third@example.test");
    await action("Create invitation").click();
    const invitation = await dialog.getByLabel("Invitation link").inputValue();
    assert.match(
      invitation.slice(origin.length),
      /^\/\?invitation=[a-f0-9]{32}$/,
    );
    assert.equal(new URL(invitation).origin, origin);
    await action("Done").click();
    await p.getByRole("link", { name: "Audit history" }).click();
    const sent = p.getByText("Invitation created", { exact: true });
    await sent.nth(1).waitFor();
    assert.equal(await sent.count(), 2);
    assert(!(await p.content()).includes(code));
    await leave("second");
    const own = await workspace(p).getAttribute("href");
    await p.getByRole("link", { name: "Members", exact: true }).click();
    await action("Organization menu").click();
    await p.getByRole("link", { name: "Join with a code" }).click();
    await p.getByLabel("Invitation code").fill(code);
    await action("Join organization").click();
    await p.waitForURL(/\/o\/[a-f0-9]{32}\/workspaces$/);
    await workspace(p).waitFor();
    assert.equal(await action("New workspace").count(), 0);
    const shared = await workspace(p).getAttribute("href");
    assert.notEqual(shared, initial);
    assert.notEqual(shared, own);
    assert.equal(await secondPageStatus(ctx, origin + initial), 404);
    await workspace(p).click();
    await heading("This workspace isn’t set up yet").waitFor();
    await current("Acme").waitFor();
    await p.goto(origin + shared.split("/w/")[0] + "/members");
    await heading("Members").waitFor();
    await p.getByRole("row").nth(2).waitFor();
    assert.equal(await p.getByRole("row").count(), 3);
    await action("Leave Acme").click();
    await p.getByRole("button", { name: "Leave", exact: true }).click();
    await workspace(p).waitFor();
    assert.equal(await workspace(p).getAttribute("href"), own);
    assert.equal(await action("Organization menu").count(), 1);
    // Someone who left can't open the shared pages from an old link.
    assert.equal((await p.goto(origin + shared)).status(), 404);
    // A verified invitation survives registration. The first person can
    // transfer ownership and leave without closing the organization.
    await p.goto(invitation);
    await p.getByText(/This invitation is unavailable/).waitFor();
    await p
      .getByRole("dialog")
      .getByRole("button", { name: "Sign out" })
      .click();
    await signIn.waitFor();
    assert.equal(p.url(), invitation);
    person = "third";
    await p.getByText(/with the invited email address/).waitFor();
    await signIn.click();
    await p.getByText(/No account found/).waitFor();
    registering = true;
    await p.getByRole("link", { name: "Create account" }).click();
    await p.waitForURL(/\/onboarding\?invitation=/);
    await p.getByText("Acme", { exact: true }).waitFor();
    assert.equal(await p.locator("header, nav, footer, aside").count(), 0);
    assert.equal(await p.getByLabel("Organization name").count(), 0);
    await shot("onboarding-invitation");
    await action("Join organization").click();
    await current("Acme").waitFor();
    assert.equal(await action("Organization menu").count(), 1);
    assert.equal(await workspace(p).getAttribute("href"), shared);
    await p.goto(invitation);
    await p.getByText(/This invitation is unavailable/).waitFor();
    await action("Close").click();
    await leave("first");
    await action("Organization menu").click();
    await p.getByRole("link", { name: "Acme", exact: true }).click();
    await p.getByRole("link", { name: "Members", exact: true }).click();
    await action("Transfer ownership to Third").click();
    await action("Transfer ownership").click();
    await action("Leave Acme").click();
    await action("Leave").click();
    await workspace(p).waitFor();
    assert.equal(await workspace(p).getAttribute("href"), initial);
    await leave("third");
    await current("Acme").waitFor();
    assert.equal(await action("Organization menu").count(), 1);
    await p.getByRole("link", { name: "Audit history" }).click();
    await p.getByText("Ownership transferred", { exact: true }).waitFor();
    await p.getByText("Member left", { exact: true }).first().waitFor();
    await shot("team-audit");
    // Someone with only an invitation code can also skip creating a new org.
    await p.getByRole("link", { name: "Members", exact: true }).click();
    await action("Invite people").click();
    await action("Create invitation").click();
    const fresh = await p.getByLabel("Invitation code").inputValue();
    await action("Done").click();
    await action("User menu").click();
    await action("Sign out").click();
    person = "fourth";
    registering = true;
    await p.getByRole("link", { name: "Create account" }).click();
    await p.waitForURL(origin + "/onboarding");
    await action("Join with a code").click();
    await p.getByLabel("Invitation code").fill(fresh);
    await action("Join organization").click();
    await current("Acme").waitFor();
    assert.equal(await action("Organization menu").count(), 1);
    await p.getByRole("link", { name: "Members", exact: true }).click();
    await action("Leave Acme").click();
    await action("Leave").click();
    await p.waitForURL(origin + "/onboarding");
    await p.goto(origin + shared);
    await p.waitForURL(origin + "/onboarding");
    await p
      .getByLabel("Organization name", { exact: true })
      .fill("Fourth Studio");
    assert.equal(await p.getByRole("textbox").count(), 1);
    await action("Create organization").click();
    await heading("Choose a provider").waitFor();
    await p.goto(origin + "/");
    await current("Fourth Studio").waitFor();
    await workspace(p).waitFor();
    await p.getByRole("link", { name: "Members", exact: true }).click();
    await action("Invite people").waitFor();
    assert.deepEqual(errors, []);
    await coverage?.finish();
  } finally {
    await browser.close();
  }
}
run(JSON.parse(readFileSync(0, "utf8"))).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
