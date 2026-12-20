const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { chromium } = require("playwright");
const { choose } = require("./combobox.cjs");
const checkPageSpacing = require("./page-spacing.cjs");

async function run({ origin, workspace, cookies }) {
  const base = origin + "/w/" + workspace;
  const browser = await chromium.launch({ headless: true, channel: "chrome" });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
  });
  await context.route("**/*", (route) =>
    new URL(route.request().url()).origin === origin
      ? route.continue()
      : route.abort(),
  );
  await context.addCookies(
    Object.entries(cookies).map(([name, value]) => ({
      name,
      value,
      url: origin,
      httpOnly: true,
      sameSite: "Lax",
    })),
  );
  const p = await context.newPage();
  p.setDefaultTimeout(8000);
  const errors = [];
  p.on("pageerror", (e) => errors.push(e.message));
  const get = (role, name) => p.getByRole(role, { name, exact: true });
  const button = (n) => get("button", n),
    link = (n) => get("link", n);
  const pick = (n, v) => choose(get("combobox", n), v);
  const snap = async (name, width = 1440) => {
    await p.setViewportSize({ width, height: 900 });
    await p.evaluate(() => document.fonts.ready);
    await checkPageSpacing(p, name);
    assert(
      await p.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth + 1,
      ),
      name + " overflow",
    );
    if (process.env.BROWSER_ARTIFACTS)
      await p.screenshot({
        path: process.env.BROWSER_ARTIFACTS + "/" + name + ".png",
        fullPage: true,
      });
  };
  async function add(name, strategy) {
    await p.goto(base + "/aliases");
    await link("Add alias").click();
    await p.getByLabel("Alias name").fill(name);
    await pick("Strategy", strategy);
    assert(await button("Save alias").isDisabled());
  }
  async function save(id) {
    await button("Save alias").click();
    await p.waitForURL(base + "/aliases/" + id);
    await button("Simulate").waitFor();
  }
  try {
    await add("workers", "weighted_round_robin");
    await p.getByLabel("Allow clients to call this alias").uncheck();
    await pick("Target 1 account or alias", "account:first");
    await pick("Target 1 model", "m");
    await pick("Target 2 account or alias", "account:second");
    await pick("Target 2 model", "m");
    await p.getByLabel("Weight", { exact: true }).first().fill("3");
    await p.getByText("75%", { exact: true }).first().waitFor();
    await p.getByText("25%", { exact: true }).first().waitFor();
    await snap("weighted-alias");
    await snap("weighted-alias-mobile", 390);
    await p.setViewportSize({ width: 1440, height: 900 });
    await save("workers");
    assert.equal(await link("Open Playground").count(), 0);
    await add("answer", "failover");
    await pick("Primary account or alias", "alias:workers");
    await pick("Fallback 1 account or alias", "account:second");
    await pick("Fallback 1 model", "blocked");
    await button("Move Fallback 1 up").click();
    assert.equal(
      await get("combobox", "Primary account or alias").getAttribute(
        "data-value",
      ),
      "account:second",
    );
    await button("Move Primary down").click();
    await snap("nested-failover");
    await save("answer");
    await button("Simulate").click();
    await p.getByText("Selected first/m", { exact: true }).waitFor();
    await snap("alias-decision");
    await link("Open Playground").click();
    await p.locator('.pg-model [data-value="answer"]').first().waitFor();
    await get("combobox", "Target").click();
    await get("option", "answer").waitFor();
    assert.equal(await get("option", "workers").count(), 0);
    await get("option", "first/m").waitFor();
    await p.keyboard.press("Escape");
    await get("textbox", "Prompt").fill("Browser alias check");
    await button("Send message").click();
    await p.getByText("A reply 🦊", { exact: true }).first().waitFor();
    // Hold the model catalog until the editor is visible, as on slower endpoints.
    let resume;
    const catalogReady = new Promise((resolve) => {
      resume = resolve;
    });
    await p.route(
      "**/api/workspace/models*",
      async (route) => {
        await catalogReady;
        await route.continue();
      },
      { times: 1 },
    );
    await p.goto(base + "/aliases/answer/edit");
    await p.locator('.alias-target [data-value="blocked"]').first().waitFor();
    await p
      .getByLabel("Description", { exact: true })
      .fill("Updated in browser");
    assert(await button("Save alias").isDisabled());
    await p.locator(".save-bar [role=status]").waitFor();
    resume();
    await save("answer");
    await p.getByText("Updated in browser", { exact: true }).waitFor();
    await button("Activity").click();
    await p.getByText("Recent executions across versions").waitFor();
    await button("Versions").click();
    await p
      .getByRole("button", { name: /^Restore revision/ })
      .first()
      .waitFor();
    await add("temporary", "direct");
    await pick("Target account or alias", "account:first");
    await pick("Target model", "m");
    await save("temporary");
    await button("Delete alias temporary?").click();
    await p
      .getByRole("dialog")
      .getByRole("button", { name: "Delete", exact: true })
      .click();
    await p.waitForURL(base + "/aliases");
    await link("answer").waitFor();
    assert.equal(await link("temporary").count(), 0);
    await snap("aliases-real");
    assert.deepEqual(errors, []);
  } catch (error) {
    console.error(errors, p.url(), await p.locator("body").innerText());
    throw error;
  } finally {
    await browser.close();
  }
}

run(JSON.parse(readFileSync(0, "utf8"))).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
