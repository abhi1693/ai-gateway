const { choose: pickOption } = require("./combobox.cjs");
// Run with scripts/test-postgres.sh --browser after the Next.js export.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

async function run({ origin, organization, workspace, cookies }) {
  const orgPath = "/o/" + organization;
  const site = origin + orgPath + "/w/" + workspace;
  const browser = await chromium.launch({ headless: true, channel: "chrome" });
  try {
    const ctx = await browser.newContext({
      viewport: { width: 390, height: 844 },
    });
    const errors = [];
    await ctx.route("**/*", (r) => {
      const u = new URL(r.request().url());
      if (u.origin === origin) return r.continue();
      errors.push(u.host);
      return r.abort();
    });
    await ctx.addCookies(
      Object.entries(cookies).map(([name, value]) => ({
        name,
        value,
        url: origin,
        httpOnly: true,
        sameSite: "Lax",
      })),
    );
    const p = await ctx.newPage();
    const coverage = await require("./coverage.cjs")(p, "openrouter");
    p.setDefaultTimeout(6000);
    p.on("pageerror", (e) => errors.push(e.message));
    const button = (name) => p.getByRole("button", { name });
    const start = button("Continue with OpenRouter");
    const finish = button("Connect account");
    const input = p.getByLabel("Authorization code", { exact: true });
    const provider = p.getByRole("link", { name: "Authorize on OpenRouter" });
    const begin = async () => {
      await start.click();
      await input.waitFor();
      const url = new URL(await provider.getAttribute("href"));
      assert.equal(url.origin + url.pathname, "https://openrouter.ai/auth");
      assert.equal(url.searchParams.has("callback_url"), false);
      assert.equal(url.searchParams.get("code_challenge_method"), "S256");
      assert.equal(await provider.getAttribute("target"), "_blank");
      assert.match(await provider.getAttribute("rel"), /noreferrer/);
      assert.equal(await input.getAttribute("type"), "password");
      assert.equal(await input.inputValue(), "");
      assert(
        await p.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth + 1,
        ),
      );
      return url.searchParams.get("code_challenge");
    };
    const submit = async (text) => {
      await input.fill(text);
      await finish.click();
    };
    await p.goto(site + "/providers/connections/add");
    await button(/^OpenRouter/).click();
    await button(/^OAuth/).click();
    await p.getByLabel("Account name").fill("studio");
    const old = await begin();
    if (process.env.BROWSER_ARTIFACTS)
      await p.screenshot({
        path: process.env.BROWSER_ARTIFACTS + "/openrouter-mobile.png",
        fullPage: true,
      });
    await input.fill("discard-me");
    await button(/^Cancel$/).click();
    assert.notEqual(await begin(), old);
    await submit("sk-or-v1-not-a-code");
    await p
      .getByRole("alert")
      .filter({ hasText: /one-time authorization code/i })
      .waitFor();
    assert.equal(await input.inputValue(), "");
    // Starting in another tab invalidates this attempt just like its timeout.
    const another = await ctx.newPage();
    await another.goto(site + "/providers/connections/add");
    await another.getByRole("button", { name: /^OpenRouter/ }).click();
    await another.getByRole("button", { name: /^OAuth/ }).click();
    await another
      .getByRole("button", { name: "Continue with OpenRouter" })
      .click();
    await another.getByLabel("Authorization code", { exact: true }).waitFor();
    await another.close();
    await submit("superseded");
    await p
      .locator("[data-sonner-toast][data-type=error]")
      .filter({ hasText: /expired/i })
      .waitFor();
    await begin();
    await submit("expired");
    await p
      .locator("[data-sonner-toast][data-type=error]")
      .filter({ hasText: /new code/i })
      .waitFor();
    assert(!(await p.locator("body").innerText()).includes("private-detail"));
    const search = p.locator(
      '.ui-select[data-name="web_search"] > .combo-input',
    );
    assert.equal(await search.inputValue(), "Inherit · Allowed");
    await pickOption(search, "block");
    await begin();
    await submit("signed-grant");
    await p.waitForURL(site + "/providers/connections/provider-studio");
    await p.getByText("Provider connected.", { exact: true }).waitFor();
    await p.setViewportSize({ width: 1366, height: 900 });
    await p.goto(site + "/providers/connections/provider-studio/edit");
    assert(await p.getByLabel("Account name").isEditable());
    assert.equal(await search.getAttribute("data-value"), "block");
    await button("Test connection").click();
    await p.getByText(/Connected · No models returned/).waitFor();
    await pickOption(search, "");
    await p.getByLabel("Enable text-to-video models").uncheck();
    await p.getByLabel("Account name").fill("design");
    assert(await button("Continue with OpenRouter").isDisabled());
    await p.getByLabel("Account name").press("Enter");

    await p.waitForURL(site + "/providers/connections/provider-design");
    await p.getByText("Provider account renamed.", { exact: true }).waitFor();
    await p.goto(site + "/providers/connections/provider-design/edit");
    assert.equal(await search.getAttribute("data-value"), "");
    assert(!(await p.getByLabel("Enable text-to-video models").isChecked()));
    if (process.env.BROWSER_ARTIFACTS)
      await p.screenshot({
        path: process.env.BROWSER_ARTIFACTS + "/oauth-account-edit.png",
        fullPage: true,
      });
    await begin();
    if (process.env.BROWSER_ARTIFACTS)
      await p.screenshot({
        path: process.env.BROWSER_ARTIFACTS + "/openrouter-desktop.png",
        fullPage: true,
      });
    await submit("replacement-grant");
    await p.waitForURL(site + "/providers/connections/provider-design");
    await p.getByText("Provider reconnected.", { exact: true }).waitFor();
    assert.deepEqual(errors, []);
    await coverage?.finish();
  } finally {
    await browser.close();
  }
}

run(JSON.parse(readFileSync(0, "utf8"))).catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
