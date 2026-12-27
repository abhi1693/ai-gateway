const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { chromium } = require("playwright");
const { choose } = require("./combobox.cjs");
const checkPageSpacing = require("./page-spacing.cjs");

async function run({ origin, organization, workspace, cookies }) {
  const orgPath = "/o/" + organization;
  const base = origin + orgPath + "/w/" + workspace;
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
  const coverage = await require("./coverage.cjs")(p, "aliases");
  p.setDefaultTimeout(8000);
  const errors = [];
  p.on("pageerror", (e) => errors.push(e.message));
  const get = (role, name) => p.getByRole(role, { name, exact: true });
  const button = (n) => get("button", n),
    link = (n) => get("link", n);
  const pick = (n, v) => choose(get("combobox", n), v);
  const snap = async (name, width = 1440) => {
    await coverage?.snapshot();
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
    await button("Save alias").click();
    await p.locator("#alias-error").waitFor();
    await p.locator("#account-0:focus").waitFor();
  }
  async function save(id) {
    await button("Save alias").click();
    await p.waitForURL(base + "/aliases/" + id);
    await button("Overview").waitFor();
  }
  try {
    await add("workers", "weighted_round_robin");
    await pick("Access", "Internal");
    await pick("Target 1 account or alias", "account:first");
    await pick("Target 1 model", "m");
    await pick("Target 2 account or alias", "account:second");
    await pick("Target 2 model", "m");
    await p.getByLabel("Weight", { exact: true }).first().fill("3");
    await p.getByText("75%", { exact: true }).first().waitFor();
    await p.getByText("25%", { exact: true }).first().waitFor();
    await pick("Strategy", "round_robin");
    assert.equal(await p.getByText("50%", { exact: true }).count(), 2);
    await pick("Strategy", "weighted_round_robin");
    await p.getByText("75%", { exact: true }).waitFor();
    await snap("weighted-alias");
    await snap("weighted-alias-mobile", 390);
    await p.setViewportSize({ width: 1440, height: 900 });
    await save("workers");
    await p.getByText("Alias created.", { exact: true }).waitFor();
    assert.equal(await button("Evaluate").count(), 0);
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
    const mode = () =>
      get("combobox", "Failover policy").evaluate(
        (element) => element.dataset.value,
      );
    const rates = p.getByLabel("Rate limits (429)", { exact: true });
    const outages = p.getByLabel("Server errors (5xx)", { exact: true });
    const failover = p.locator(".alias-card").filter({ has: rates });
    async function checkPolicy(expected, checked) {
      assert.equal(await mode(), expected);
      const choices = failover.getByRole("checkbox");
      assert.equal(await choices.count(), 8);
      assert.equal(await choices.filter({ visible: true }).count(), 8);
      assert.equal(await rates.isChecked(), checked);
      assert(await outages.isChecked());
      if (process.env.BROWSER_ARTIFACTS) {
        await failover.evaluate((node) =>
          node.scrollIntoView({ block: "center", behavior: "instant" }),
        );
        await failover.screenshot({
          path:
            process.env.BROWSER_ARTIFACTS + "/failover-" + expected + ".png",
        });
      }
    }
    await checkPolicy("automatic", true);
    await rates.uncheck();
    await checkPolicy("custom", false);
    await rates.check();
    assert.equal(await mode(), "custom");
    assert((await outages.isVisible()) && (await outages.isChecked()));
    await outages.uncheck();
    await rates.uncheck();
    await rates.check();
    assert.equal(await outages.isChecked(), false);
    await pick("Failover policy", "automatic");
    assert((await rates.isChecked()) && (await outages.isChecked()));
    await outages.uncheck();
    assert.equal(await mode(), "custom");
    await outages.check();
    await pick("Maximum provider attempts", "2");
    await rates.uncheck();
    await p
      .getByLabel("Retry timeouts and interrupted requests", { exact: true })
      .check();
    await snap("custom-failover-mobile", 390);
    await p.setViewportSize({ width: 1440, height: 900 });
    await save("answer");
    await button("Evaluate").waitFor();
    await snap("alias-overview");
    await button("Evaluate").click();
    await pick("Evaluation token", { label: "Testing" });
    await button("Check requests").click();
    await p.getByText("Compatible", { exact: true }).waitFor();
    await snap("alias-evaluate");
    await button("Overview").click();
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
    await get("textbox", "Prompt").fill("Keep chatting");
    await button("Send message").click();
    await p.getByText("A reply 🦊", { exact: true }).nth(1).waitFor();
    await p.goto(base + "/aliases/answer");
    await button("Activity").click();
    await p.getByText("Successful failovers", { exact: true }).waitFor();
    await p.getByText("Server error", { exact: true }).first().waitFor();
    await p.getByText("Kept on fallback", { exact: true }).waitFor();
    await snap("alias-failover-activity");
    await snap("alias-failover-activity-mobile", 390);
    await p.setViewportSize({ width: 1440, height: 900 });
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
    assert.equal(
      await get("combobox", "Failover policy").evaluate(
        (element) => element.dataset.value,
      ),
      "custom",
    );
    assert.equal(
      await get("combobox", "Maximum provider attempts").getAttribute(
        "data-value",
      ),
      "2",
    );
    assert.equal(
      await p.getByLabel("Rate limits (429)", { exact: true }).isChecked(),
      false,
    );
    assert.equal(
      await p
        .getByLabel("Retry timeouts and interrupted requests", { exact: true })
        .isChecked(),
      true,
    );
    await p
      .getByLabel("Description", { exact: true })
      .fill("Updated in browser");
    assert(await button("Save alias").isDisabled());
    await p.locator(".save-bar").getByRole("status").waitFor();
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
    await p.goto(base + "/aliases/temporary/edit");
    await pick("Access", "Internal");
    await pick("Access", "Disabled");
    await button("Responses").click();
    await pick("Structured output", "require");
    await pick("Maximum answer attempts", "2");
    await button("Task rules").click();
    await button("Add task rule").click();
    await p.getByLabel("Exact task ID or routing task").fill("summarize");
    await pick("Add model in priority order", "m");
    await button("Limits").click();
    await p.getByLabel("Web searches", { exact: true }).fill("0");
    await button("Routing").click();
    await button("Save alias").click();
    await p.waitForURL(base + "/aliases/temporary");
    assert.equal(await link("Open Playground").count(), 0);
    const saved = (
      await (
        await context.request.get(origin + "/api/workspace", {
          headers: { "X-Workspace-ID": workspace },
        })
      ).json()
    ).aliases.temporary;
    assert.equal(saved.enabled, false);
    assert.equal(saved.published, false);
    assert.equal(saved.max_searches, 0);
    assert.equal(saved.structured_output, "require");
    assert.equal(saved.max_attempts, 2);
    assert.deepEqual(saved.task_rules, { summarize: ["m"] });
    await p.goto(base + "/aliases/temporary/edit");
    assert.equal(
      await get("combobox", "Access").evaluate(
        (element) => element.dataset.value,
      ),
      "Disabled",
    );
    assert.equal(
      await button("Responses").locator(".segment-count").innerText(),
      "2",
    );
    assert.equal(
      await button("Task rules").locator(".segment-count").innerText(),
      "1",
    );
    assert.equal(
      await button("Limits").locator(".segment-count").innerText(),
      "1",
    );
    await link("Cancel").click();
    await button("Delete alias temporary?").click();
    await p
      .getByRole("dialog")
      .getByRole("button", { name: "Delete", exact: true })
      .click();
    await p.waitForURL(base + "/aliases");
    await link("answer").waitFor();
    assert.equal(await link("temporary").count(), 0);
    await snap("aliases-real");
    const connection = base + "/providers/connections/provider-first";
    await p.goto(connection + "/edit");
    await pick("Recovery policy", "custom");
    await pick("Pause requests to", "connection");
    await p.getByLabel("Failures before cooldown").fill("4");
    await p.getByLabel("Initial cooldown (seconds)").fill("15");
    await p.getByLabel("Maximum cooldown (seconds)").fill("120");
    await p.getByLabel("Slow call threshold (ms)").fill("15000");
    await snap("custom-circuit");
    await snap("custom-circuit-mobile", 390);
    await button("Save changes").click();
    await p.waitForURL(connection);
    await p.getByText("Per connection", { exact: true }).waitFor();
    await p.goto(connection + "/edit");
    await p.getByLabel("Failures before cooldown").waitFor();
    assert.equal(
      await p.getByLabel("Slow call threshold (ms)").inputValue(),
      "15000",
    );
    assert.equal(
      await p.getByLabel("Failures before cooldown").inputValue(),
      "4",
    );
    assert.deepEqual(errors, []);
    await coverage?.finish();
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
