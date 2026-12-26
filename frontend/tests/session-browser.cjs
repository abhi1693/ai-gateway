// The external redirect goes only to the test server's synthetic OIDC consent page.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

async function run({ origin }) {
  const browser = await chromium.launch({ headless: true, channel: "chrome" });
  try {
    const ctx = await browser.newContext({
      viewport: { width: 1440, height: 900 },
    });
    const errors = [];
    let person = "first";
    await ctx.route("**/*", async (r) => {
      const url = new URL(r.request().url());
      if (url.origin === origin) return r.continue();
      if (
        url.origin === "https://login.test" &&
        url.pathname === "/authorize"
      ) {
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
    const selection = () => action("Switch account").click();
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
    const editor = p.getByRole("dialog", { name: "Rename account" });
    const input = editor.getByRole("textbox", {
      name: "Account label",
      exact: true,
    });
    const unnamed = p.getByRole("button", { name: /^Rename Account / });
    const focused = (target) =>
      target.evaluate((el) => document.activeElement === el);
    const checkEditor = async (size, expectedHint) => {
      await input.waitFor();
      assert(await focused(input));
      assert.equal(await action("Add account").count(), 0);
      assert.equal(
        await editor.getByRole("button", { name: /Sign out/ }).count(),
        0,
      );
      const layout = await input.evaluate((el) => {
        const box = el.getBoundingClientRect();
        const description = el.getAttribute("aria-describedby");
        const hint = description && document.getElementById(description);
        const help = hint?.getBoundingClientRect();
        const actions = el.form
          .querySelector(".actions")
          .getBoundingClientRect();
        return {
          fullWidth:
            Math.abs(box.width - el.form.getBoundingClientRect().width) < 1,
          hint: hint?.textContent ?? null,
          stacked: help
            ? help.top >= box.bottom && actions.top >= help.bottom
            : actions.top >= box.bottom,
          contained: el.form.scrollWidth <= el.form.clientWidth + 1,
        };
      });
      assert.deepEqual(layout, {
        fullWidth: true,
        hint: expectedHint,
        stacked: true,
        contained: true,
      });
      await shot("account-rename-" + size);
    };
    const saveLabel = async (value) => {
      await input.fill(value);
      await action("Save label").click();
      const renamed = value ? action("Rename " + value) : unnamed;
      await renamed.waitFor();
      assert(await focused(renamed));
      await p
        .getByText(value ? "Account renamed." : "Account label removed.", {
          exact: true,
        })
        .waitFor();
    };
    const dialog = p.getByRole("dialog", { name: "Switch account" });
    p.on("pageerror", (e) => errors.push(e.message));
    await Promise.all([
      p.waitForResponse((r) => r.url() === origin + "/auth/accounts"),
      p.goto(origin),
    ]);
    const mark = p.locator(".poster .brand img");
    await mark.evaluate((img) => img.decode());
    const icon = await p.locator('link[rel="icon"]').getAttribute("href");
    assert.equal(await mark.getAttribute("src"), icon);
    await shot("sign-in");
    await action("Create account").click();
    await workspace(p).waitFor();
    assert.equal(await p.locator("aside .brand img").getAttribute("src"), icon);
    const initial = await workspace(p).getAttribute("href");
    const secondTab = await ctx.newPage();
    await secondTab.goto(origin + initial);
    await secondTab
      .getByRole("heading", { name: "Overview", exact: true })
      .waitFor();
    await selection();
    assert.equal(
      await dialog.getByRole("button", { name: /Sign out/ }).count(),
      1,
    );
    await unnamed.click();
    await checkEditor("desktop", null);
    await saveLabel("Home");
    await action("Rename Home").click();
    // A zero-width space can arrive via paste. Keep the rejected draft editable.
    const invalid = "Per\u200bsonal";
    await input.fill(invalid);
    await input.press("Enter");
    await editor
      .getByRole("alert")
      .filter({ hasText: "hidden characters" })
      .waitFor();
    assert.equal(await input.inputValue(), invalid);
    assert.equal(await input.getAttribute("aria-invalid"), "true");
    assert(await focused(input));
    await saveLabel("Personal");
    await secondTab
      .getByRole("button", { name: "Switch account", exact: true })
      .getByText("Personal", { exact: true })
      .waitFor();
    assert.equal(secondTab.url(), origin + initial);
    await action("Close accounts").click();
    await p.getByRole("link", { name: "Profile" }).click();
    const profileName = p.getByRole("heading", {
      name: "Personal",
      exact: true,
    });
    await profileName.waitFor();
    await p.reload();
    await profileName.waitFor();
    await p.getByRole("link", { name: "Workspaces", exact: true }).click();
    await workspace(p).waitFor();
    await selection();
    person = "cancel";
    await action("Add account").click();
    await p.getByText(/Sign-in cancelled/).waitFor();
    assert.equal(await workspace(p).getAttribute("href"), initial);
    await selection();
    person = "second";
    await action("Add account").click();
    await dialog.getByText(/isn’t registered/).waitFor();
    await action("Create account").click();
    await p.getByText("Account connected.").waitFor();
    const second = await workspace(p).getAttribute("href");
    assert.notEqual(second, initial);
    await secondTab.waitForURL(origin + "/account/workspaces");
    await workspace(secondTab).waitFor();
    assert.equal(await workspace(secondTab).getAttribute("href"), second);
    await secondTab.close();
    await selection();
    await unnamed.click();
    await saveLabel("Research");
    await shot("account-switcher");
    await action("Switch to Personal").click();
    await p.waitForFunction(
      (href) =>
        document.querySelector(".data-table a")?.getAttribute("href") === href,
      initial,
    );
    assert.equal(await workspace(p).getAttribute("href"), initial);
    await workspace(p).click();
    await p.getByRole("heading", { name: "Overview", exact: true }).waitFor();
    await p.setViewportSize({ width: 390, height: 844 });
    await action("Open menu").click();
    await selection();
    await action("Switch to Research").waitFor();
    await shot("account-switcher-mobile");
    const renameResearch = action("Rename Research");
    await renameResearch.click();
    await checkEditor("mobile", "Leave blank to reset.");
    await input.fill("Discarded");
    await p.keyboard.press("Escape");
    await renameResearch.waitFor();
    assert(await focused(renameResearch));
    await renameResearch.click();
    assert.equal(await input.inputValue(), "Research");
    await action("Cancel").click();
    await renameResearch.waitFor();
    assert(await focused(renameResearch));
    await p.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    await selection();
    await action("Sign out of Personal").click();
    await p.getByRole("heading", { name: "Choose an account" }).waitFor();
    await shot("account-chooser");
    person = "third";
    await action("Add account").click();
    await p.getByText(/isn’t registered/).waitFor();
    await action("Create account").waitFor();
    await p.getByRole("button", { name: /Research/ }).click();
    await workspace(p).waitFor();
    assert.equal(await workspace(p).getAttribute("href"), second);
    await action("Open menu").click();
    await selection();
    assert.equal(await action("Switch to Personal").count(), 0);
    // The static export already contains the link before the browser has
    // checked whether the previous session is gone.
    const [signedOut] = await Promise.all([
      p.waitForResponse((r) => r.url() === origin + "/auth/accounts"),
      action("Sign out").click(),
    ]);
    assert.equal(signedOut.status(), 401);
    person = "first";
    await p.getByRole("link", { name: "Sign in", exact: true }).click();
    await workspace(p).waitFor();
    assert.equal(await workspace(p).getAttribute("href"), initial);
    await action("Open menu").click();
    await selection();
    await action("Rename Personal").click();
    await saveLabel("");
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
