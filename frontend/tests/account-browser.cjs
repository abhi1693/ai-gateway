const { chromium } = require("playwright");
const checkPageSpacing = require("./page-spacing.cjs");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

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
    const task = p.getByRole("combobox", { name: "Model task" });
    await task.selectOption("embedding");
    await p.getByText("Reference only", { exact: true }).first().waitFor();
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
    await link("Design studio").click();
    await p.waitForURL(origin + second);
    await button("Switch workspace").click();
    await shot("workspace-switcher");
    await p.keyboard.press("Escape");
    await link("Models").click();
    await link("Workspace models").waitFor();
    await p
      .getByRole("searchbox", { name: "Search models" })
      .fill("gpt-6.3-astra");
    await link("GPT-6.3 Astra").click();
    await p.getByRole("heading", { name: /Workspace performance/ }).waitFor();
    await shot("catalog-workspace-detail");
    await link("OpenAI · Subscription").click();
    await p.getByText("Image generation via Codex", { exact: true }).waitFor();
    await link("Workspace performance").click();
    await p.getByRole("table", { name: "workspace measurements" }).waitFor();
    assert.equal(await link("New job").count(), 0);
    await link("OpenAI").first().click();
    await link("Add with OAuth").waitFor();
    await link("Provider accounts").first().click();
    const openai = link("Manage OpenAI accounts");
    await openai.click();
    await link("Add with OAuth").click();
    await p.getByText(/Use your ChatGPT subscription/).waitFor();
    await button("Back").click();
    await link("Add API key").click();
    await p.getByLabel("Account name", { exact: true }).fill("studio-key");
    await p
      .getByLabel("API key", { exact: true })
      .fill("synthetic-for-local-test");
    await button("Connect OpenAI").click();
    await p.getByRole("heading", { name: "studio-key", exact: true }).waitFor();
    await link("View models").waitFor();
    await p
      .getByRole("navigation")
      .getByRole("link", { name: "Provider accounts" })
      .click();
    await openai.waitFor();
    await shot("provider-directory");
    await p
      .getByRole("searchbox", { name: "Search providers or accounts" })
      .fill("studio-key");
    assert.equal(
      await p.getByRole("link", { name: /Manage .* accounts/ }).count(),
      1,
    );
    await openai.click();
    await link("studio-key").waitFor();
    await shot("provider-accounts");
    await another.goto(
      origin + "/w/" + first + "/providers/connections?provider=openai",
    );
    await another.getByRole("link", { name: "Add with OAuth" }).waitFor();
    assert.equal(await another.getByText("studio-key").count(), 0);
    await another.goto(origin + "/w/" + first + "/tokens");
    await link("Account").click();
    await link("Profile").click();
    await link("Publishing").waitFor();
    await p.getByText("Paused", { exact: true }).waitFor();
    await p.getByText("gpt-5-mini", { exact: true }).first().waitFor();
    await shot("profile");
    await p.setViewportSize({ width: 320, height: 720 });
    await shot("profile-narrow");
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
    await button("Trends").click();
    await p.getByRole("heading", { name: "Token breakdown" }).waitFor();
    await p.getByText("No decision cache lookups in this period.").waitFor();
    await shot("account-trends");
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
    await p.setViewportSize({ width: 390, height: 844 });
    await shot("account-logs-mobile");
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
    await p.setViewportSize({ width: 390, height: 844 });
    assert.equal(await button("Provider health").count(), 0);
    assert.equal(await button("Diagnostics").count(), 0);
    assert.equal(await button("Explore").count(), 0);
    await automatic();
    await button("Open menu").click();
    await link("Logs").click();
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
