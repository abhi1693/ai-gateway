const { chromium } = require("playwright");
const checkPageSpacing = require("./page-spacing.cjs");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

async function checkChartTooltip(interval, screenshot) {
  const chart = interval.locator("xpath=ancestor::figure");
  const tooltip = chart.locator(".chart-tooltip");
  await tooltip.waitFor();
  assert.equal(await interval.getAttribute("data-active"), "true");
  assert(
    (await interval.getAttribute("aria-label")).startsWith(
      await tooltip.locator("strong").innerText(),
    ),
  );
  const frame = await chart.boundingBox();
  const bar = await interval.boundingBox();
  const tip = await tooltip.boundingBox();
  assert(
    tip.x >= frame.x - 1 && tip.x + tip.width <= frame.x + frame.width + 1,
  );
  assert(
    tip.y >= 0 && tip.y + tip.height <= interval.page().viewportSize().height,
  );
  const gap = Math.max(tip.x - bar.x - bar.width, bar.x - tip.x - tip.width);
  if (gap >= 0) {
    assert(gap <= 16, "Tooltip should sit beside the highlighted interval");
  } else {
    const center = bar.x + bar.width / 2;
    assert(tip.x <= center && center <= tip.x + tip.width);
    assert(
      tip.y + tip.height <= bar.y || tip.y >= bar.y + bar.height,
      "On narrow plots the tooltip should clear the highlighted interval",
    );
  }
  if (screenshot && process.env.BROWSER_ARTIFACTS)
    await interval.page().screenshot({
      path: process.env.BROWSER_ARTIFACTS + "/" + screenshot + ".png",
    });
}

async function run({ origin, cookies, first }) {
  const browser = await chromium.launch({ headless: true, channel: "chrome" });
  try {
    const desktop = { width: 1915, height: 938 };
    const ctx = await browser.newContext({ viewport: desktop });
    const errors = [];
    await ctx.route("**/*", (r) => {
      const url = new URL(r.request().url());
      if (url.origin !== origin) {
        errors.push(url.host);
        return r.abort();
      }
      if (url.pathname.startsWith("/api/workspace")) {
        const id = new URL(r.request().frame().url()).pathname.split("/")[2];
        if (!id || id !== r.request().headers()["x-workspace-id"])
          errors.push("scope mismatch " + url.pathname);
      }
      return r.continue();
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
    p.setDefaultTimeout(7000);
    p.on("pageerror", (e) => errors.push(e.message));
    const link = (name) => p.getByRole("link", { name, exact: true });
    const button = (name) => p.getByRole("button", { name, exact: true });
    const checkCharts = async () => {
      const charts = p.locator(".usage-chart");
      await charts.first().waitFor();
      for (const chart of await charts.all()) {
        const last = chart.locator(".chart-interval").last();
        await last.hover();
        await checkChartTooltip(last);
      }
      await p.mouse.move(0, 0);
      await p.locator(".chart-tooltip").waitFor({ state: "hidden" });
    };
    const shot = async (name) => {
      await checkPageSpacing(p, name);
      assert(
        await p.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth + 1,
        ),
        name,
      );
      assert(
        await p.locator(".catalog-view .provider-icon").evaluateAll((icons) =>
          icons.every((icon) => {
            const rect = icon.getBoundingClientRect();
            const logo = icon.firstElementChild.getBoundingClientRect();
            return (
              logo.right <= rect.right + 1 && logo.bottom <= rect.bottom + 1
            );
          }),
        ),
        name + " provider logos fit their containers",
      );
      if (process.env.BROWSER_ARTIFACTS)
        await p.screenshot({
          path: process.env.BROWSER_ARTIFACTS + "/" + name + ".png",
          fullPage: !(await p.getByRole("dialog").isVisible()),
        });
    };
    await p.goto(origin);
    await p.waitForURL(origin + "/account/workspaces");
    await link("Providers").click();
    await link("OpenAI").waitFor();
    await shot("catalog-providers");
    await link("OpenAI").click();
    await link("Documentation").waitFor();
    await shot("catalog-openai");
    await link("Models").click();
    const localModel = "qwen3:4b-instruct-2507-q4_K_M";
    await link(localModel).waitFor();
    const availability = p.getByRole("combobox", { name: "Availability" });
    await availability.selectOption("local");
    await p.getByText("Disabled", { exact: true }).waitFor();
    await p.getByText("8,192", { exact: true }).waitFor();
    assert.equal(await p.getByText("Default workspace · lab").count(), 3);
    assert.equal(await p.getByText(/^Checked /).count(), 3);
    await shot("catalog-local-models");
    await p.setViewportSize({ width: 390, height: 844 });
    await shot("catalog-local-models-mobile");
    await p.setViewportSize(desktop);
    await link("Ollama").first().click();
    await link(localModel).waitFor();
    await shot("catalog-local-provider");
    await link(localModel).click();
    await p.waitForURL(origin + "/w/" + first + "/models/*");
    await p.getByRole("heading", { name: localModel, exact: true }).waitFor();
    await link("Models").click();
    await link(localModel).waitFor();
    await p
      .getByRole("combobox", { name: "Catalog provider" })
      .selectOption("ollama");
    await availability.selectOption("workspace");
    assert.equal(await link("gemma2:2b").count(), 0);
    assert.equal(await link("gemma3:1b").count(), 1);
    await shot("workspace-catalog-local");
    await p.goto(origin + "/account/models");
    const task = p.getByRole("combobox", { name: "Model task" });
    await task.selectOption("embedding");
    await p.getByText("Reference only", { exact: true }).first().waitFor();
    assert.equal(await link(localModel).count(), 0);
    await shot("catalog-embeddings");
    await button("Clear filters").click();
    await shot("catalog-models");
    await button("Filters").click();
    await p.getByRole("combobox", { name: "Capability" }).selectOption("mask");
    await p
      .getByRole("searchbox", { name: "Search models" })
      .fill("gpt-image-2");
    await p.getByRole("heading", { name: /^[0-9]+ models?$/ }).waitFor();
    await link("GPT Image 2").click();
    await link("OpenRouter").waitFor();
    await link("Scheduled shutdown · Feb 10, 2027").waitFor();
    assert.equal(await p.locator(".catalog-retirement").count(), 1);
    await shot("catalog-image");
    await p.setViewportSize({ width: 360, height: 800 });
    await shot("catalog-image-mobile");
    await link("GPT Image 2.6 Flare").click();
    await p.getByRole("heading", { name: "GPT Image 2.6 Flare" }).waitFor();
    assert.equal(await p.locator(".catalog-retirement").count(), 0);
    await link("All models").click();
    await task.selectOption("speech");
    await shot("catalog-speech-mobile");
    await p.setViewportSize(desktop);
    await link("Workspaces").click();
    await button("New workspace").click();
    const modal = p.getByRole("dialog");
    await modal.getByLabel("Name", { exact: true }).fill("Staging");
    await modal
      .getByLabel("Description", { exact: true })
      .fill("Test changes before shipping");
    await shot("workspace-new");
    await button("Create workspace").click();
    await link("Staging").waitFor();
    await button("Edit Staging").click();
    await modal.getByLabel("Name", { exact: true }).fill("Design studio");
    await button("Save changes").click();
    await link("Design studio").waitFor();
    await p
      .getByRole("link", {
        name: "Default workspace estimated cost, last 30 days",
      })
      .waitFor();
    await p.getByText("60 of 90 calls priced").waitFor();
    assert.equal(await p.getByText("No activity", { exact: true }).count(), 1);
    await shot("workspaces");
    const second = await link("Design studio").getAttribute("href");
    assert.match(second, /^\/w\/[a-f0-9]{32}\/overview$/);
    const another = await ctx.newPage();
    await another.goto(origin + "/w/" + first + "/tokens");
    await another.getByRole("button", { name: /Switch workspace/ }).waitFor();
    // Keep the isolation check open, but run interactions in the foreground.
    // Chrome throttles animation frames used by Playwright in background tabs.
    await p.bringToFront();
    await link("Design studio").click();
    await p.waitForURL(origin + second);
    await button("Switch workspace").click();
    await shot("workspace-switcher");
    await p.keyboard.press("Escape");
    await link("Models").click();
    await link("Workspace models").waitFor();
    await p
      .getByText("Checking workspace availability…")
      .waitFor({ state: "hidden" });
    assert.equal(await link(localModel).count(), 0);
    await p
      .getByRole("searchbox", { name: "Search models" })
      .fill("gpt-6.3-astra");
    await link("GPT-6.3 Astra").click();
    await p.getByRole("heading", { name: /Workspace performance/ }).waitFor();
    await shot("catalog-workspace-detail");
    await link("OpenAI · Subscription").click();
    await p.getByText("Image generation via Codex", { exact: true }).waitFor();
    await link("Workspace performance").click();
    await p.getByText(/No measured calls for these offerings/).waitFor();
    assert.equal(await link("Open Playground").count(), 0);
    await link("OpenAI").first().click();
    await link("Add account").waitFor();
    await link("Provider accounts").first().click();
    const openai = link("Manage OpenAI accounts");
    await openai.click();
    await link("Add account").click();
    await p.getByRole("button", { name: /^OAuth/ }).click();
    await button("Continue with ChatGPT").waitFor();
    assert.equal(await p.locator(".provider-permissions select").count(), 8);
    await shot("provider-add-chatgpt");
    await button("Back").click();
    await p.getByRole("button", { name: /^API key/ }).click();
    await p.getByLabel("Account name", { exact: true }).fill("studio-key");
    const key = p.getByLabel("API key", { exact: true });
    await key.fill("expired");
    await button("Test connection").click();
    await p.getByText(/Provider returned HTTP 401/).waitFor();
    assert(
      !(await p.locator("body").innerText()).includes(
        "never forward credentials",
      ),
    );
    await p
      .getByLabel("API key", { exact: true })
      .fill("synthetic-for-local-test");
    await button("Test connection").click();
    await p.getByText(/Connected · 1 model ·/).waitFor();
    await shot("provider-tested");
    await button("Connect OpenAI").click();
    await p.getByRole("heading", { name: "studio-key", exact: true }).waitFor();
    await link("View models").waitFor();
    await link("studio-demo").waitFor();
    await link("Edit studio-key").click();
    assert.equal(await key.inputValue(), "");
    await button("Test connection").click();
    await p.getByText(/Connected · 1 model ·/).waitFor();
    const accountName = p.getByLabel("Account name", { exact: true });
    assert(await accountName.isEditable());
    assert.equal(await p.getByText("Rename account").count(), 0);
    await p.getByLabel("Concurrent requests").fill("5");
    await accountName.fill("codex");
    await p.getByText(/The name codex is reserved/).waitFor();
    assert(await accountName.evaluate((field) => !field.checkValidity()));
    await accountName.fill("studio-main");
    assert(await accountName.evaluate((field) => field.checkValidity()));
    const search = p.locator('select[name="web_search"]');
    await search.selectOption("block");
    await button("Test connection").click();
    await p.getByText(/Connected · 1 model ·/).waitFor();
    await shot("provider-renaming");
    await button("Save changes").click();
    await link("Edit studio-main").click();
    assert.equal(await accountName.inputValue(), "studio-main");
    assert.equal(await search.inputValue(), "block");
    assert.equal(await p.getByLabel("Concurrent requests").inputValue(), "5");
    await button("Test connection").click();
    await p.getByText(/Connected · 1 model ·/).waitFor();
    await shot("provider-tested-edit");
    await p
      .getByRole("navigation")
      .getByRole("link", { name: "Provider accounts" })
      .click();
    await openai.waitFor();
    await shot("provider-directory");
    await p
      .getByRole("searchbox", { name: "Search providers or accounts" })
      .fill("studio-main");
    assert.equal(
      await p.getByRole("link", { name: /Manage .* accounts/ }).count(),
      1,
    );
    await openai.click();
    await link("studio-main").waitFor();
    await link("studio-demo").waitFor();
    await shot("provider-accounts");
    await another.goto(
      origin + "/w/" + first + "/providers/connections?provider=openai",
    );
    await another.getByRole("link", { name: "Add account" }).waitFor();
    assert.equal(await another.getByText("studio-main").count(), 0);
    await another.goto(origin + "/w/" + first + "/tokens");
    await link("Account").click();
    await link("Profile").click();
    await link("Publishing").waitFor();
    await p.getByText("Paused", { exact: true }).waitFor();
    await p.getByText("gpt-5-mini", { exact: true }).first().waitFor();
    await shot("profile");
    await p.setViewportSize({ width: 320, height: 720 });
    await shot("profile-narrow");
    await checkCharts();
    const tokenRow = p.getByRole("row").filter({ has: link("Publishing") });
    const nameCell = await tokenRow.getByRole("cell").first().boundingBox();
    const createdCell = await tokenRow.getByRole("cell").last().boundingBox();
    assert(
      createdCell.y >= nameCell.y + nameCell.height,
      "Stack the creation date below the token name",
    );
    await p.setViewportSize(desktop);
    await button("Estimated cost").click();
    await p.waitForURL(/measure=estimated_usd/);
    await p.getByText(/Estimates exclude unpriced calls/).waitFor();
    await link("Research").click();
    await p.waitForURL(
      origin + "/w/" + first + "/tokens/" + "2".padStart(32, "0"),
    );
    await button("Switch workspace").click();
    await link("Design studio").click();
    await p.waitForURL(origin + second.replace("/overview", "/tokens"));
    assert.equal(await link("Publishing").count(), 0);
    await button("Switch workspace").click();
    await p.getByRole("link", { name: /^Default workspace/ }).click();
    await p.waitForURL(origin + "/w/" + first + "/tokens");
    await link("Publishing").waitFor();
    await link("Account").click();
    await link("Activity").click();
    await p.getByText("gpt-5-mini", { exact: true }).first().waitFor();
    const automatic = async () => {
      assert.equal(
        await p.getByRole("combobox", { name: "Traffic", exact: true }).count(),
        0,
      );
      assert.equal(
        await p.getByRole("button", { name: /^Refresh/ }).count(),
        0,
      );
      assert.equal(
        await p.getByText("Live traffic", { exact: true }).count(),
        0,
      );
    };
    await automatic();
    await shot("account-activity");
    await checkCharts();
    const activityTable = p.getByRole("table", { name: "model activity" });
    const activitySearch = p.getByRole("searchbox", {
      name: "Search model activity",
    });
    await activitySearch.fill("qwen3");
    const localActivity = activityTable.getByRole("link", { name: localModel });
    await localActivity.waitFor();
    assert(
      (await localActivity.getAttribute("href")).startsWith("/account/logs?"),
    );
    await activityTable.getByText("1 of 2 calls reported").waitFor();
    await activityTable.getByText("Unpriced").waitFor();
    await shot("account-local-activity");
    await button("Trends").click();
    await p.getByRole("heading", { name: "Token breakdown" }).waitFor();
    await p.getByText("No decision cache lookups in this period.").waitFor();
    await shot("account-trends");
    await checkCharts();
    assert.equal(await button("Explore").count(), 0);
    await p.setViewportSize({ width: 390, height: 844 });
    await shot("account-trends-mobile");
    for (const name of ["Workspace", "Period"]) {
      const control = await p
        .getByRole("combobox", { name, exact: true })
        .boundingBox();
      assert(
        control.width >= 140,
        name + " needs room for the selected value and arrow",
      );
    }
    await p.setViewportSize(desktop);
    await button("Overview").click();
    const scope = p.getByRole("combobox", { name: "Workspace", exact: true });
    await scope.selectOption({ label: "Design studio" });
    await p.getByText("No activity in this period").waitFor();
    await scope.selectOption({ label: "All workspaces" });
    await p.getByText("gpt-5-mini", { exact: true }).first().waitFor();
    await link("Logs").click();
    await p.getByRole("table", { name: "requests" }).waitFor();
    await p.getByRole("figure", { name: "Finished requests" }).waitFor();
    await automatic();
    await shot("account-logs");
    const intervals = p.locator(".log-trend .chart-interval");
    await intervals.last().hover();
    await checkChartTooltip(intervals.last(), "tooltip-desktop");
    await intervals.first().hover();
    await checkChartTooltip(intervals.first());
    await p.mouse.move(0, 0);
    await p.locator(".chart-tooltip").waitFor({ state: "hidden" });
    await p.setViewportSize({ width: 390, height: 844 });
    await shot("account-logs-mobile");
    const middle = Math.floor((await intervals.count()) / 2);
    await intervals.nth(middle).click();
    await checkChartTooltip(intervals.nth(middle), "tooltip-mobile");
    await p.keyboard.press("ArrowRight");
    await checkChartTooltip(intervals.nth(middle + 1));
    await p.keyboard.press("Escape");
    await p.locator(".chart-tooltip").waitFor({ state: "hidden" });
    await p.setViewportSize(desktop);
    await button("Provider calls").click();
    await p.getByRole("table", { name: "provider calls" }).waitFor();
    await link("Older requests").click();
    await p.getByRole("table", { name: "provider calls" }).waitFor();
    await link("Newest").click();
    await button("Requests").click();
    await p
      .getByRole("link", { name: /Open trace/ })
      .first()
      .click();
    await modal.getByText("Provider calls", { exact: true }).first().waitFor();
    await shot("account-trace");
    const trace = modal.getByLabel("Trace ID", { exact: true });
    const id = await trace.inputValue();
    await button("Next request").click();
    await modal.getByText("Provider calls", { exact: true }).first().waitFor();
    assert.notEqual(await trace.inputValue(), id);
    await button("Previous request").click();
    await modal.getByText("Provider calls", { exact: true }).first().waitFor();
    assert.equal(await trace.inputValue(), id);
    await modal.getByText("View JSON").click();
    const raw = modal.locator("details").filter({ hasText: "View JSON" });
    const metadata = raw.getByRole("textbox", {
      name: "Trace metadata",
      exact: true,
    });
    assert.equal(JSON.parse(await metadata.inputValue()).job.trace_id, id);
    await raw.getByRole("button", { name: "Copy", exact: true }).click();
    await modal.getByText("Copied.", { exact: true }).waitFor();
    await shot("account-metadata");
    await p.keyboard.press("Escape");
    await scope.selectOption({ label: "Design studio" });
    await p.getByText(/No matching requests/).waitFor();
    await p.setViewportSize({ width: 390, height: 844 });
    await p.goto(origin + "/account/workspaces");
    await link("Design studio").waitFor();
    await p.getByText("60 of 90 calls priced").waitFor();
    await shot("account-mobile");
    await button("Open menu").click();
    await button("Switch workspace").click();
    await shot("switcher-mobile");
    await p.keyboard.press("Escape");
    assert.equal(
      await button("Switch workspace").getAttribute("aria-expanded"),
      "false",
    );
    await p.keyboard.press("Escape");
    await link("Design studio").click();
    await p.waitForURL(origin + second);
    await p.getByRole("heading", { name: "Overview", exact: true }).waitFor();
    await automatic();
    await p.getByText("No activity in this period", { exact: true }).waitFor();
    await shot("workspace-empty");
    await p.goto(origin + "/w/" + first + "/overview");
    await p.getByText("gpt-5-mini", { exact: true }).first().waitFor();
    await shot("workspace-overview-mobile");
    await p.setViewportSize({ width: 1440, height: 900 });
    await shot("workspace-overview");
    await checkCharts();
    await p.getByRole("link", { name: /View all model activity/ }).click();
    await p.waitForURL(/#model-activity$/);
    await activitySearch.fill(localModel);
    await localActivity.waitFor();
    await p.evaluate(() => window.scrollTo(0, 0));
    await shot("workspace-local-activity");
    await p.setViewportSize({ width: 390, height: 844 });
    await shot("workspace-local-activity-mobile");
    await localActivity.click();
    await p.waitForURL(origin + "/w/" + first + "/logs?*");
    assert.equal(new URL(p.url()).searchParams.get("model"), localModel);
    await p.getByRole("table", { name: "requests" }).waitFor();
    await p
      .getByRole("link", { name: /Open trace/ })
      .first()
      .waitFor();
    assert.equal(await p.getByRole("link", { name: /Open trace/ }).count(), 2);
    await p.goto(origin + "/w/" + first + "/overview");
    await p.getByText("gpt-5-mini", { exact: true }).first().waitFor();
    await p.setViewportSize({ width: 390, height: 844 });
    assert.equal(await button("Provider health").count(), 0);
    assert.equal(await button("Diagnostics").count(), 0);
    assert.equal(await button("Explore").count(), 0);
    await automatic();
    await button("Open menu").click();
    await link("Logs").click();
    await checkCharts();
    await p
      .getByRole("link", { name: /Open trace/ })
      .first()
      .click();
    await modal.getByText("Timeline", { exact: true }).waitFor();
    assert(await modal.evaluate((e) => e.scrollWidth <= e.clientWidth + 1));
    await shot("workspace-log-mobile");
    await button("Close request details").click();
    await button("Open menu").click();
    await link("Account").click();
    await p.setViewportSize({ width: 1440, height: 900 });
    await button("Make Design studio default").click();
    await button("Make Default workspace default").click();
    await button("Delete Design studio").click();
    assert(await button("Delete workspace").isDisabled());
    await modal.getByLabel("Workspace name").fill("Design studio");
    await button("Delete workspace").click();
    await modal.waitFor({ state: "hidden" });
    assert.equal(await link("Design studio").count(), 0);
    assert.equal((await p.goto(origin + second)).status(), 404);
    await another.reload();
    assert.equal(new URL(another.url()).pathname, "/w/" + first + "/tokens");
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
run(JSON.parse(readFileSync(0, "utf8"))).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
