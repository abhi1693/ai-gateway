const { choose: pickOption } = require("./combobox.cjs");
const { chromium } = require("playwright");
const checkTables = require("./table.cjs");
const checkPageSpacing = require("./page-spacing.cjs");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

async function checkChartTooltip(interval, screenshot) {
  const chart = interval.locator("xpath=ancestor::figure");
  const tooltip = chart.locator(".chart-tooltip");
  await tooltip.waitFor();
  assert.equal(await interval.getAttribute("data-active"), "true");
  const accessibleName = await interval.getAttribute("aria-label");
  assert(accessibleName.includes(await tooltip.locator("strong").innerText()));
  const tick = interval.locator("small");
  if (await tick.count()) {
    assert(accessibleName.startsWith((await tick.innerText()).trim() + ". "));
  }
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

async function run({ origin, organization, cookies, first }) {
  const orgPath = "/o/" + organization;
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
        const id = new URL(r.request().frame().url()).pathname.split("/")[4];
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
    const coverage = await require("./coverage.cjs")(p, "account");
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
      await coverage?.snapshot();
      await checkPageSpacing(p, name);
      await checkTables(p, name);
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
    await p.waitForURL(origin + orgPath + "/workspaces");
    await link("Providers").click();
    await link("OpenAI").waitFor();
    await p
      .getByRole("row")
      .filter({ has: link("Anthropic (Claude)") })
      .getByText("API key", { exact: true })
      .waitFor();
    assert.equal(
      await p.getByText("Disabled here", { exact: true }).count(),
      0,
    );
    await shot("catalog-providers");
    await link("OpenAI").click();
    await link("Documentation").waitFor();
    await shot("catalog-openai");
    await link("Models").click();
    const localModel = "qwen3:4b-instruct-2507-q4_K_M";
    await link(localModel).waitFor();
    const availability = p.getByRole("combobox", { name: "Availability" });
    await pickOption(availability, "local");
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
    await p.waitForURL(origin + orgPath + "/w/" + first + "/models/*");
    await p.getByRole("heading", { name: localModel, exact: true }).waitFor();
    await link("Models").click();
    await link(localModel).waitFor();
    await pickOption(
      p.getByRole("combobox", { name: "Catalog provider" }),
      "ollama",
    );
    await pickOption(availability, "workspace");
    assert.equal(await link("gemma2:2b").count(), 0);
    assert.equal(await link("gemma3:1b").count(), 1);
    await shot("workspace-catalog-local");
    await p.goto(origin + orgPath + "/models");
    const task = p.getByRole("combobox", { name: "Model task" });
    await pickOption(task, "embedding");
    await link("Text Embedding 3 Small")
      .locator("xpath=ancestor::tr")
      .getByText("Supported", { exact: true })
      .waitFor();
    assert.equal(await link(localModel).count(), 0);
    await shot("catalog-embeddings");
    await button("Clear filters").click();
    await shot("catalog-models");
    await button("Filters").click();
    await pickOption(p.getByRole("combobox", { name: "Capability" }), "mask");
    await p
      .getByRole("searchbox", { name: "Search models" })
      .fill("gpt-image-2");
    await p.getByRole("heading", { name: /^\d+ models?$/ }).waitFor();
    const imageModel = link("GPT Image 2");
    const logo = imageModel
      .locator("xpath=ancestor::td")
      .locator(".provider-icon img");
    await logo.evaluate((img) => img.decode());
    await imageModel.click();
    await p.getByText("Family · GPT Image", { exact: true }).waitFor();
    await link("OpenRouter").waitFor();
    const workspaceAccess = link("Open a workspace to check access");
    assert.equal(await workspaceAccess.count(), 1);
    assert.equal(
      await workspaceAccess.getAttribute("href"),
      orgPath + "/workspaces",
    );
    assert.equal(await p.locator(".catalog-path-foot").count(), 0);
    await link("Scheduled shutdown · Feb 10, 2027").waitFor();
    assert.equal(await p.locator(".catalog-retirement").count(), 1);
    await shot("catalog-image");
    await p.setViewportSize({ width: 360, height: 800 });
    await shot("catalog-image-mobile");
    await link("GPT Image 2.6 Flare").click();
    await p.getByRole("heading", { name: "GPT Image 2.6 Flare" }).waitFor();
    assert.equal(await p.locator(".catalog-retirement").count(), 0);
    await link("All models").click();
    await pickOption(task, "speech");
    await shot("catalog-speech-mobile");
    await p.setViewportSize(desktop);
    await link("Workspaces").click();
    await button("New workspace").click();
    const modal = p.getByRole("dialog");
    await modal.getByLabel("Name", { exact: true }).fill("Staging");
    await modal
      .getByLabel("Description", { exact: true })
      .fill("Test changes before shipping");
    const catalogInterval = modal.getByLabel(
      "Model catalog refresh interval (minutes)",
    );
    assert.equal(await catalogInterval.inputValue(), "60");
    await catalogInterval.fill("1441");
    assert(await button("Create workspace").isDisabled());
    await catalogInterval.fill("120");
    await shot("workspace-new");
    // A failed save stays in the modal and must not leave a banner on the page.
    await p.route("**/api/account/workspaces", (r) => r.abort(), { times: 1 });
    await button("Create workspace").click();
    const problem = modal.locator("[data-sonner-toast][data-type=error]");
    await problem
      .getByText("Could not reach AI Gateway. Please try again.")
      .waitFor();
    assert.equal(
      await p
        .locator("[role=alert]")
        .filter({ hasText: "Could not reach AI Gateway" })
        .count(),
      0,
    );
    assert.equal(
      await p.locator("[data-sonner-toast][data-type=error]").count(),
      1,
    );
    await problem.getByRole("button", { name: "Dismiss notification" }).hover();
    await shot("workspace-error-toast");
    await problem.getByRole("button", { name: "Dismiss notification" }).click();
    await problem.waitFor({ state: "detached" });
    await button("Create workspace").click();
    await link("Staging").waitFor();
    await button("Edit Staging").click();
    assert.equal(await catalogInterval.inputValue(), "120");
    await catalogInterval.fill("180");
    await modal.getByLabel("Name", { exact: true }).fill("Design studio");
    await button("Save changes").click();
    await link("Design studio").waitFor();
    await p.reload();
    await button("Edit Design studio").click();
    assert.equal(await catalogInterval.inputValue(), "180");
    await modal.getByRole("button", { name: "Cancel" }).click();
    await p
      .getByRole("link", { name: "Default workspace costs this month" })
      .waitFor();
    assert.equal(
      await p.getByText(/unpriced|unresolved|\d priced/i).count(),
      0,
    );
    assert.equal(await p.getByText("No calls", { exact: true }).count(), 1);
    await shot("workspaces");
    await p.route("**/api/account/workspaces/*/default", (r) => r.abort(), {
      times: 1,
    });
    await button("Make Design studio default").click();
    const failure = p.locator("[data-sonner-toast][data-type=error]");
    await failure
      .getByText("Could not reach AI Gateway. Please try again.")
      .waitFor();
    assert.equal(
      await p
        .getByText("Could not reach AI Gateway. Please try again.")
        .count(),
      1,
    );
    await failure.getByRole("button", { name: "Dismiss notification" }).hover();
    await shot("workspaces-page-error");
    await failure.getByRole("button", { name: "Dismiss notification" }).click();
    await failure.waitFor({ state: "detached" });
    const second = await link("Design studio").getAttribute("href");
    assert.match(second, /^\/o\/[a-f0-9]{32}\/w\/[a-f0-9]{32}\/overview$/);
    const another = await ctx.newPage();
    await another.goto(origin + orgPath + "/w/" + first + "/tokens");
    await another.getByRole("button", { name: /Switch workspace/ }).waitFor();
    // Keep the isolation check open, but run interactions in the foreground.
    // Chrome throttles animation frames used by Playwright in background tabs.
    await p.bringToFront();
    await link("Design studio").click();
    await p.waitForURL(origin + second);
    await button("Switch workspace").click();
    await shot("workspace-switcher");
    const workspaceSearch = p.getByRole("searchbox", {
      name: "Find workspace",
    });
    await workspaceSearch.fill("Design");
    const option = (name) =>
      p.locator(".scope-menu").getByRole("link", { name });
    await option("Design studio").waitFor();
    assert.equal(await option(/^Default workspace/).count(), 0);
    await workspaceSearch.press("Escape");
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
    assert.equal(
      await p.locator(".provider-permissions [role=combobox]").count(),
      8,
    );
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
    const toast = p.locator("[data-sonner-toast]");
    await toast.getByText("Provider connected.", { exact: true }).waitFor();
    await toast.getByRole("button", { name: "Dismiss notification" }).click();
    await toast.waitFor({ state: "hidden" });
    await link("studio-demo").waitFor();
    await link("Edit studio-key").click();
    assert.equal(await key.inputValue(), "");
    await button("Test connection").click();
    await p.getByText(/Connected · 1 model ·/).waitFor();
    const accountName = p.getByLabel("Account name", { exact: true });
    assert(await accountName.isEditable());
    assert.equal(await p.getByText("Rename organization").count(), 0);
    await p.getByLabel("Concurrent requests").fill("5");
    await accountName.fill("codex");
    await p.getByText(/The name codex is reserved/).waitFor();
    assert(await accountName.evaluate((field) => !field.checkValidity()));
    await accountName.fill("studio-main");
    assert(await accountName.evaluate((field) => field.checkValidity()));
    const search = p.locator(
      '.ui-select[data-name="web_search"] > .combo-input',
    );
    await pickOption(search, "block");
    await button("Test connection").click();
    await p.getByText(/Connected · 1 model ·/).waitFor();
    await shot("provider-renaming");
    await button("Save changes").click();
    await link("Edit studio-main").click();
    assert.equal(await accountName.inputValue(), "studio-main");
    assert.equal(await search.getAttribute("data-value"), "block");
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
      origin +
        orgPath +
        "/w/" +
        first +
        "/providers/connections?provider=openai",
    );
    await another.getByRole("link", { name: "Add account" }).waitFor();
    assert.equal(await another.getByText("studio-main").count(), 0);
    await another.goto(origin + orgPath + "/w/" + first + "/tokens");
    await p.locator(".scope-name").first().click();
    await button("User menu").click();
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
    await button("API spend").click();
    await p.waitForURL(/measure=estimated_usd/);
    await p.locator(".usage-total").filter({ hasText: /\$/ }).waitFor();
    assert.equal(
      await p.getByText(/unpriced|unresolved|calls priced/i).count(),
      0,
    );
    await link("Research").click();
    await p.waitForURL(
      origin + orgPath + "/w/" + first + "/tokens/" + "2".padStart(32, "0"),
    );
    await button("Switch workspace").click();
    await workspaceSearch.fill("Design studio");
    await workspaceSearch.press("ArrowDown");
    assert(
      await option("Design studio").evaluate(
        (a) => a === document.activeElement,
      ),
    );
    await p.keyboard.press("Enter");
    await p.waitForURL(origin + second.replace("/overview", "/tokens"));
    assert.equal(await link("Publishing").count(), 0);
    await button("Switch workspace").click();
    await option(/^Default workspace/).click();
    await p.waitForURL(origin + orgPath + "/w/" + first + "/tokens");
    await link("Publishing").waitFor();
    await p.locator(".scope-name").first().click();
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
    assert.equal(await p.locator(".usage-report .cost-strip").count(), 0);
    await p.locator(".activity-metrics").getByText("Known API spend").waitFor();
    const identity = button("User menu");
    const checkUserMenu = async () => {
      const box = await identity.boundingBox();
      assert(box, "User menu is visible");
      const gap = p.viewportSize().width - box.x - box.width;
      assert(
        gap >= 0 && gap <= 32 && box.y >= 0 && box.y <= 24,
        "User menu stays at the top right",
      );
    };
    await checkUserMenu();
    await p.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await checkUserMenu();
    await p.evaluate(() => window.scrollTo(0, 0));

    // Match the viewport to the report for the full-page README screenshot.
    if (process.env.BROWSER_ARTIFACTS) {
      const height = await p.evaluate(
        () => document.documentElement.scrollHeight,
      );
      await p.setViewportSize({ ...desktop, height });
      await checkUserMenu();
    }
    await shot("account-activity");
    if (process.env.BROWSER_ARTIFACTS) await p.setViewportSize(desktop);
    await checkCharts();
    const activityTable = p.getByRole("table", { name: "model activity" });
    const activitySearch = p.getByRole("searchbox", {
      name: "Search model activity",
    });
    await activitySearch.fill("qwen3");
    const localActivity = activityTable.getByRole("link", { name: localModel });
    await localActivity.waitFor();
    assert(
      (await localActivity.getAttribute("href")).startsWith(orgPath + "/logs?"),
    );
    await activityTable.getByText("1 of 2 calls reported").waitFor();
    assert.equal(
      await activityTable
        .getByText(/unpriced|unresolved|calls priced/i)
        .count(),
      0,
    );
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
    await pickOption(scope, { label: "Design studio" });
    await p.getByText("No activity in this period").waitFor();
    await pickOption(scope, { label: "All workspaces" });
    await p.getByText("gpt-5-mini", { exact: true }).first().waitFor();
    await link("Logs").click();
    await p.getByRole("table", { name: "requests" }).waitFor();
    assert.equal(
      (await p.locator(".log-filters > summary").textContent()).trim(),
      "Filters",
    );
    await p.getByRole("figure", { name: "Finished requests" }).waitFor();
    await automatic();
    await shot("account-logs");
    const intervals = p.locator(".log-trend .chart-interval");
    assert.equal(
      await p.locator(".log-trend .plot-area").getByRole("button").count(),
      await intervals.count(),
    );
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
    const timeline = modal.getByRole("table", { name: "Request timeline" });
    await timeline.waitFor();
    assert.equal(await timeline.locator("thead button").count(), 0);
    assert.equal(await modal.locator(".pager").count(), 0);
    const trace = modal
      .getByRole("group", { name: "Trace ID" })
      .locator("code");
    const id = await trace.innerText();
    await button("Next request").click();
    await modal.getByText("Provider calls", { exact: true }).first().waitFor();
    assert.notEqual(await trace.innerText(), id);
    await button("Previous request").click();
    await modal.getByText("Provider calls", { exact: true }).first().waitFor();
    assert.equal(await trace.innerText(), id);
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
    await pickOption(scope, { label: "Design studio" });
    await p.getByText(/No matching requests/).waitFor();
    await p.setViewportSize({ width: 390, height: 844 });
    await p.goto(origin + orgPath + "/workspaces");
    await link("Design studio").waitFor();
    await p
      .getByRole("link", { name: "Default workspace costs this month" })
      .waitFor();
    assert.equal(
      await p.getByText(/unpriced|unresolved|\d priced/i).count(),
      0,
    );
    await shot("account-mobile");
    await link("Design studio").click();
    await p.waitForURL(origin + second);
    await button("Switch workspace").click();
    await shot("switcher-mobile");
    await p.keyboard.press("Escape");
    assert.equal(
      await button("Switch workspace").getAttribute("aria-expanded"),
      "false",
    );
    await p.getByRole("heading", { name: "Overview", exact: true }).waitFor();
    await automatic();
    await p.getByText("No activity in this period").waitFor();
    assert.equal(
      await p.getByRole("link", { name: "Resume setup" }).count(),
      0,
    );
    await shot("workspace-empty");
    await p.goto(origin + orgPath + "/w/" + first + "/overview");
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
    await p.waitForURL(origin + orgPath + "/w/" + first + "/logs?*");
    assert.equal(new URL(p.url()).searchParams.get("model"), localModel);
    await p.getByRole("table", { name: "requests" }).waitFor();
    await p
      .getByRole("link", { name: /Open trace/ })
      .first()
      .waitFor();
    assert.equal(await p.getByRole("link", { name: /Open trace/ }).count(), 2);
    await p.goto(origin + orgPath + "/w/" + first + "/overview");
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
    await p.locator(".scope-name").first().click();
    await p.setViewportSize({ width: 1440, height: 900 });
    await p.goto(origin + orgPath + "/activity");
    await button("Costs").click();
    await p
      .locator(".cost-headline")
      .getByText("60 / 88", { exact: true })
      .waitFor();
    await checkCharts();
    await shot("costs-account");
    assert.equal(await button("Budgets").count(), 0);
    await link("Budgets").click();
    await p.waitForURL(origin + orgPath + "/budgets");
    await p.getByRole("heading", { name: "Budgets", exact: true }).waitFor();
    await button("New budget").click();
    assert.equal(
      await modal.getByLabel("Applies to").getAttribute("data-value"),
      "account",
    );
    await modal.getByLabel("Limit in USD").fill("10");
    await button("Create budget").click();
    await toast.getByText("Budget created.", { exact: true }).waitFor();
    await shot("budget-confirmation");
    await p
      .getByRole("progressbar", { name: "Spend against All workspaces" })
      .waitFor();
    await button("New budget").click();
    await pickOption(modal.getByLabel("Applies to"), "workspace");
    await pickOption(modal.getByLabel("Workspace", { exact: true }), first);
    await pickOption(modal.getByLabel("Reset unit"), "day");
    await modal.getByLabel("Limit in USD").fill("5");
    await pickOption(modal.getByLabel("When the limit is reached"), "enforce");
    const counting = modal.getByLabel("Input token counting");
    assert.equal(await counting.inputValue(), "Estimated");
    await pickOption(counting, "adaptive");
    const margin = modal.getByLabel("Safety margin (%)");
    assert.equal(await margin.inputValue(), "10");
    await margin.fill("15");
    await button("Create budget").click();
    await p
      .getByRole("progressbar", { name: "Spend against Default workspace" })
      .waitFor();
    await p.getByText("Adaptive · +15%", { exact: true }).waitFor();
    await shot("account-budgets");
    await link("Activity").click();
    await button("Costs").click();
    await pickOption(p.getByLabel("Workspace", { exact: true }), {
      label: "Design studio",
    });
    await p
      .getByText("No provider calls match this period and filters.")
      .waitFor();
    await p.goto(origin + orgPath + "/w/" + first + "/overview?view=costs");
    await p
      .locator(".cost-headline")
      .getByText("60 / 88", { exact: true })
      .waitFor();
    const groups = p.getByRole("combobox", { name: "Group costs by" });
    await groups.click();
    assert.equal(
      await p.getByRole("option", { name: "Workspace", exact: true }).count(),
      0,
    );
    await groups.press("Escape");
    await pickOption(groups, "role");
    await p
      .getByRole("button", { name: "First answer", exact: true })
      .waitFor();
    await pickOption(groups, "provider");
    await p.getByRole("button", { name: "OpenAI", exact: true }).waitFor();
    await p.setViewportSize({ width: 320, height: 730 });
    await shot("costs-mobile");
    await p.setViewportSize({ width: 1440, height: 900 });
    assert.equal(await button("Budgets").count(), 0);
    await link("Budgets").click();
    await p.waitForURL(origin + orgPath + "/w/" + first + "/budgets");
    await p
      .getByRole("table", { name: "budgets" })
      .getByText("Enforce")
      .waitFor();
    assert.equal(
      await p.getByRole("heading", { name: /workspace limit/i }).count(),
      0,
    );
    assert.equal(
      await link("Account budgets").getAttribute("href"),
      orgPath + "/budgets",
    );
    await button("New budget").click();
    assert.equal(
      await modal.getByLabel("Applies to").inputValue(),
      "Workspace",
    );
    const amountField = modal.getByLabel("Limit in USD");
    const resetField = modal.getByLabel("Reset every");
    const unitField = modal.getByLabel("Reset unit");
    const alignment = await Promise.all(
      [amountField, resetField, unitField].map((field) => field.boundingBox()),
    );
    for (const rect of alignment) {
      assert(
        Math.abs(rect.y - alignment[0].y) < 1 &&
          Math.abs(rect.height - alignment[0].height) < 1,
        JSON.stringify(alignment),
      );
    }
    const policy = modal.getByRole("combobox", {
      name: "When the limit is reached",
    });
    assert.equal(await policy.inputValue(), "Track only");
    await policy.click();
    assert.deepEqual(await modal.getByRole("option").allTextContents(), [
      "Track only",
      "Enforce",
    ]);
    await policy.press("Escape");
    await modal.waitFor();
    await resetField.fill("3");
    const preview = modal.locator("#budget-next-reset");
    const quarterly = await preview.innerText();
    assert(quarterly.includes("UTC"));
    await resetField.fill("1");
    await shot("workspace-budget-editor");
    await p.setViewportSize({ width: 390, height: 844 });
    assert(await modal.evaluate((el) => el.scrollWidth <= el.clientWidth + 1));
    await shot("budget-editor-mobile");
    await p.setViewportSize({ width: 1440, height: 900 });
    const monthlyReset = (await preview.innerText()).replace(
      /^Next reset\s+/,
      "",
    );
    await amountField.fill("1.549");
    await button("Create budget").click();
    await p.getByText("Track only", { exact: true }).waitFor();
    assert.equal(
      await p.getByText(/alerts reached|alert threshold|unresolved/i).count(),
      0,
    );
    const monthlyRow = p.getByRole("row").filter({ hasText: "Every month" });
    await monthlyRow.getByText(monthlyReset, { exact: true }).waitFor();
    const meter = monthlyRow.getByRole("progressbar", {
      name: "Spend against This workspace",
    });
    const checkMeter = async (tone, status) => {
      await monthlyRow
        .locator('.budget-meter[data-tone="' + tone + '"]')
        .getByText(status, { exact: true })
        .waitFor();
      assert.equal(await meter.getAttribute("data-tone"), tone);
      assert((await meter.getAttribute("aria-valuetext")).includes(status));
      return meter.evaluate((el) => getComputedStyle(el).accentColor);
    };
    const colors = new Set([await checkMeter("limit", "4.6% over")]);
    await shot("costs-budgets");
    await p.setViewportSize({ width: 390, height: 844 });
    await shot("budgets-mobile");
    await p.setViewportSize({ width: 1440, height: 900 });
    await button("Switch workspace").click();
    await option("Design studio").click();
    await p.waitForURL(origin + second.replace("/overview", "/budgets"));
    await p.getByText("No budgets set.", { exact: true }).waitFor();
    assert.equal(await p.getByRole("progressbar").count(), 0);
    await button("Switch workspace").click();
    await option(/^Default workspace/).click();
    await p.waitForURL(origin + orgPath + "/w/" + first + "/budgets");
    await checkMeter("limit", "4.6% over");
    for (const [amount, tone, status] of [
      ["1.62", "limit", "At limit"],
      ["1.8", "high", "90% used"],
      ["2.025", "warning", "80% used"],
      ["5", "normal", "32.4% used"],
    ]) {
      await button("Edit budget for This workspace · Every month").click();
      await modal.getByLabel("Limit in USD").fill(amount);
      await button("Save changes").click();
      await modal.waitFor({ state: "hidden" });
      colors.add(await checkMeter(tone, status));
    }
    assert.equal(colors.size, 4);
    await button("New budget").click();
    await pickOption(modal.getByLabel("Applies to"), "provider");
    await pickOption(modal.getByLabel("Provider", { exact: true }), "openai");
    await amountField.fill("3");
    await resetField.fill("7");
    await pickOption(unitField, "day");
    await button("Create budget").click();
    await button("Edit budget for OpenAI · Every 7 days").waitFor();
    await button("New budget").click();
    await pickOption(modal.getByLabel("Applies to"), "model");
    const picker = modal.getByRole("combobox", {
      name: "Provider",
      exact: true,
    });
    assert.equal(
      await modal.getByText(/Enter model ID|Choose from catalog/i).count(),
      0,
    );
    const searchOptions = p.getByRole("searchbox", { name: "Search options" });
    await pickOption(picker, "custom");
    await modal.getByText(/No models available/).waitFor();
    assert(
      await modal
        .getByRole("combobox", { name: "Model", exact: true })
        .isDisabled(),
    );
    assert(await button("Create budget").isDisabled());
    await picker.click();
    await searchOptions.fill("olla");
    await searchOptions.press("ArrowDown");
    await searchOptions.press("Enter");
    assert.equal(await picker.inputValue(), "Ollama");
    const modelBox = modal.getByRole("combobox", {
      name: "Model",
      exact: true,
    });
    await modelBox.press("ArrowDown");
    assert.equal(
      await searchOptions.getAttribute("aria-activedescendant"),
      await p.getByRole("option").first().getAttribute("id"),
    );
    assert.equal(
      await p.getByRole("option", { name: "studio-demo" }).count(),
      0,
    );
    await searchOptions.fill("not-in-the-catalog");
    const noMatches = p.getByRole("option", { name: "No matches" });
    await noMatches.waitFor();
    assert.equal(await noMatches.getAttribute("aria-selected"), "false");
    assert(await noMatches.isDisabled());
    await searchOptions.press("Enter");
    assert.equal(await modelBox.getAttribute("aria-expanded"), "true");
    await searchOptions.fill("gemma3");
    await p.getByRole("option", { name: "gemma3:1b" }).waitFor();
    await shot("budget-model-filter");
    await p.setViewportSize({ width: 390, height: 844 });
    await shot("budget-model-mobile");
    await p.setViewportSize(desktop);
    await searchOptions.press("Enter");
    await pickOption(picker, "openai");
    assert.equal(await modelBox.getAttribute("data-value"), "");
    await modelBox.click();
    assert.equal(await p.getByRole("option", { name: "gemma3:1b" }).count(), 0);
    // Use a published offering. The earlier connection test does not import a catalog.
    const openaiModel = await p
      .getByRole("listbox")
      .locator('[role="option"]:not([aria-disabled="true"])')
      .first()
      .getAttribute("data-value");
    assert(openaiModel);
    await searchOptions.fill(openaiModel);
    await p.getByRole("option", { name: openaiModel, exact: true }).click();
    await amountField.fill("2");
    await resetField.fill("6");
    await pickOption(unitField, "hour");
    await button("Create budget").click();
    await button(
      "Edit budget for " + openaiModel + " · Every 6 hours",
    ).waitFor();
    await p.getByText("Model · OpenAI", { exact: true }).waitFor();
    await shot("workspace-budgets");
    await link("Account budgets").click();
    assert.equal(
      await p
        .getByRole("progressbar", { name: "Spend against OpenAI" })
        .count(),
      0,
    );
    await p.getByText("32.4% used", { exact: true }).first().waitFor();
    assert.equal(
      await p
        .getByRole("progressbar", { name: "Spend against Default workspace" })
        .count(),
      2,
    );
    await p.goto(origin + orgPath + "/w/" + first + "/budgets");
    await link("Overview").click();
    await button("Costs").click();
    await p.getByRole("button", { name: /Review 28 unresolved/ }).click();
    const table = p.getByRole("table", { name: "provider charges" });
    await table.getByRole("button").first().click();
    await p.getByLabel("Confirmed charge in USD").fill("0.00005");
    await button("Preview changes").click();
    await button("Confirm correction").waitFor();
    await shot("costs-adjustment");
    await button("Confirm correction").click();
    await p.getByRole("button", { name: /Review 27 unresolved/ }).waitFor();
    const download = p.waitForEvent("download");
    await button("Export calls").click();
    assert.equal((await download).suggestedFilename(), "gateway-costs.csv");
    await button("Reconcile").click();
    await pickOption(p.getByLabel("Provider", { exact: true }), "openai");
    await p.getByLabel("Statement total (USD)").fill("0.50");
    await button("Compare").click();
    await p
      .getByRole("table", { name: "statements" })
      .getByText("$0.50", { exact: true })
      .first()
      .waitFor();
    await shot("costs-statement");
    const directory = await p.goto(origin + orgPath + "/workspaces");
    assert.equal(directory.status(), 200);
    await link("Design studio").waitFor();
    assert.equal(await link("Design studio").getAttribute("href"), second);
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
    assert.equal(
      new URL(another.url()).pathname,
      orgPath + "/w/" + first + "/tokens",
    );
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
