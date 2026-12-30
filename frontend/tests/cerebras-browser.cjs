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
      viewport: { width: 1440, height: 940 },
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
    const coverage = await require("./coverage.cjs")(p, "cerebras");
    p.setDefaultTimeout(6000);
    p.on("pageerror", (e) => errors.push(e.message));
    const button = (name) => p.getByRole("button", { name });
    const link = (name) => p.getByRole("link", { name, exact: true });
    const shot = async (name) => {
      await p.evaluate(() => document.fonts.ready);
      if (process.env.BROWSER_ARTIFACTS)
        await p.screenshot({
          path: process.env.BROWSER_ARTIFACTS + "/cerebras-" + name + ".png",
          animations: "disabled",
        });
    };
    await p.goto(site + "/providers/connections");
    const manage = link("Manage Cerebras accounts");
    await manage.waitFor();
    await shot("directory");
    await manage.locator("img").waitFor();
    await manage.click();
    await link("Add account").click();
    await p.getByLabel("Account name", { exact: true }).fill("fast");
    const key = p.getByLabel("API key", { exact: true });
    await key.fill("first-fixture");
    const test = async () => {
      await button("Test connection").click();
      await p.getByText(/Connected · 2 models/).waitFor();
    };
    await test();
    await shot("connect");
    await button("Connect Cerebras").click();
    await link("Edit fast").click();
    assert.equal(await key.inputValue(), "");
    await p.getByLabel("Concurrent requests").fill("4");
    await shot("edit");
    await key.fill("fixture-secret");
    await test();
    await button("Save changes").click();
    await link("Edit fast").waitFor();
    await link("Edit fast").click();
    assert.equal(await p.getByLabel("Concurrent requests").inputValue(), "4");
    assert.equal(await key.inputValue(), "");
    await p.setViewportSize({ width: 390, height: 844 });
    await p.goto(site + "/playground?target=fast%2Fgpt-oss-120b");
    await p
      .getByRole("textbox", { name: "Prompt", exact: true })
      .fill("Say hello");
    await button("Send message").click();
    await p.getByText("A reply 🦊", { exact: true }).waitFor();
    await shot("playground");
    await p.goto(site + "/providers/connections/provider-fast");
    await button("Disconnect fast?").click();
    await p
      .getByRole("dialog")
      .getByRole("button", { name: "Disconnect", exact: true })
      .click();
    await p
      .getByText("Provider account disconnected.", { exact: true })
      .waitFor();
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
