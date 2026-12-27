const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { chromium, expect } = require("@playwright/test");
const { choose } = require("./combobox.cjs");
const checkPageSpacing = require("./page-spacing.cjs");

async function run({ origin, organization, workspace, cookies, token }) {
  const orgPath = "/o/" + organization;
  const base = origin + orgPath + "/w/" + workspace;
  const home = base + "/caching";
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
  const page = await context.newPage();
  const coverage = await require("./coverage.cjs")(page, "caching");
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const by = (role, name, parent = page) =>
    parent.getByRole(role, { name, exact: true });
  const button = (n) => by("button", n);
  const link = (n) => by("link", n);
  const input = (n) => page.getByLabel(n, { exact: true });
  const pick = (n, v) => choose(by("combobox", n), v);
  const set = (n, v) => by("button", v, by("group", n)).click();
  const text = (n) => page.getByText(n, { exact: true }).first().waitFor();
  const ttl = () => input("Time to live (seconds)");
  async function snap(name, width = 1440) {
    await coverage?.snapshot();
    await page.setViewportSize({ width, height: 900 });
    await page.evaluate(() => document.fonts.ready);
    await checkPageSpacing(page, name);
    assert(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth + 1,
      ),
      name + " overflow",
    );
    if (process.env.BROWSER_ARTIFACTS)
      await page.screenshot({
        path: process.env.BROWSER_ARTIFACTS + "/cache-" + name + ".png",
        fullPage: true,
      });
  }
  async function confirm(title, action) {
    await button(title).click();
    const d = page.getByRole("dialog");
    await by("button", action, d).click();
    await d.waitFor({ state: "hidden" });
  }
  // Responses are published after the final downstream write. An immediate
  // repeat can still join the first request, so wait until reuse is observable.
  async function waitForEntries(id, count) {
    await expect
      .poll(
        async () => {
          const state = await context.request.get(
            origin + "/api/workspace/caching",
            {
              headers: { "X-Workspace-ID": workspace },
            },
          );
          assert.equal(state.status(), 200);
          const info = (await state.json()).connections.find(
            (c) => c.id === id,
          );
          return info.usage.entries;
        },
        { timeout: 8000, message: "Published responses in the selected cache" },
      )
      .toBe(count);
  }
  async function chat(expected, content = "Browser test") {
    const reply = await context.request.post(origin + "/v1/chat/completions", {
      headers: { Authorization: "Bearer " + token },
      data: {
        model: "summarize",
        messages: [{ role: "user", content }],
      },
    });
    assert.equal(reply.status(), 200);
    assert.equal(reply.headers()["x-ai-cache-status"], expected);
  }
  async function saveAlias() {
    await button("Save alias").click();
    await page.waitForURL(base + "/aliases/summarize");
    await button("Overview").waitFor();
  }
  try {
    await page.goto(base + "/overview");
    await link("Caching").click();
    await page.waitForURL(home);
    await text("Local");
    await text("Selected aliases");
    const live = page.getByRole("row").filter({ has: link("live-only") });
    assert.match(await live.innerText(), /Deduplicate only/);
    await snap("home");
    await snap("home-mobile", 390);
    await link("Add cache").click();
    await page.waitForURL(home + "/add");
    const name = input("Cache name");
    await name.fill("  local  ");
    await text("That name is already in use.");
    assert(await button("Connect cache").isDisabled());
    await name.fill("Article summaries");
    const memory = input("Memory limit (MiB)");
    assert.equal(await memory.inputValue(), "64");
    assert.equal(await input("Maximum entry size (KiB)").inputValue(), "512");
    await memory.fill("257");
    assert(await button("Test cache").isDisabled());
    await memory.fill("24");
    await input("Maximum entry size (KiB)").fill("256");
    await input("Use as the workspace default").check();
    assert.equal(
      await page.locator(".cache-test").getByRole("status").count(),
      0,
    );
    await button("Test cache").click();
    await page.getByText(/Test passed/).waitFor();
    await snap("add-mobile", 390);
    await snap("add");
    await memory.fill("32");
    assert.equal(await page.getByText(/Test passed/).count(), 0);
    await button("Connect cache").click();
    await by("heading", "Article summaries").waitFor();
    const connection = page.url();
    const id = connection.split("/").at(-1);
    assert.match(id, /^[a-f0-9]{32}$/);
    const dialog = page.getByRole("dialog");
    await button("Delete cache Article summaries").click();
    await by("button", "Switch to Local and delete", dialog).waitFor();
    await by("button", "Cancel", dialog).click();
    await page.goto(home + "/local");
    await button("Make Local the default").click();
    await text("Workspace default");
    await page.goto(home);
    await button("Make Article summaries the default").click();
    await text("Article summaries is now the workspace default.");
    await page.goto(connection);
    assert.equal(
      await page.locator(".cache-test").getByRole("status").count(),
      0,
    );
    await button("Test cache").click();
    await page.getByText(/Test passed/).waitFor();
    await snap("connection");

    // A concurrent edit must preserve the first tab's draft and revision.
    await link("Edit cache").click();
    await name.fill("My draft");
    const other = await context.newPage();
    await other.goto(connection + "/edit");
    await other.getByLabel("Cache name").fill("Articles");
    await by("button", "Save changes", other).click();
    await other.waitForURL(connection);
    await other.close();
    await button("Save changes").click();
    await page
      .getByText(/Reload before saving/)
      .first()
      .waitFor();
    assert.equal(await name.inputValue(), "My draft");
    await page.goto(home);
    await link("Edit defaults").click();
    await ttl().fill("0");
    assert(await button("Save defaults").isDisabled());
    await ttl().fill("900");
    await pick("Default cache", "local");
    await snap("defaults");
    await button("Save defaults").click();
    await page.waitForURL(home);
    await text("Expires after 15 minutes");
    await link("Edit caching for summarize").click();
    await set("Use for this alias", "On");
    await set("Reuse the prompt prefix", "On");
    await pick("Cache connection", id);
    await ttl().fill("86401");
    await button("Save alias").click();
    await page.locator("#alias-error").waitFor();
    await ttl().fill("3600");
    await text("Reuses the completed answer for 1 hour.");
    await pick("Reuse mode", "deduplicate");
    await text(
      "Joins if the first request is still running. Otherwise it starts a new call.",
    );
    await pick("Reuse mode", "exact");
    await snap("alias");
    await snap("alias-mobile", 390);
    await snap("alias-small", 320);
    await page.setViewportSize({ width: 390, height: 900 });
    await saveAlias();
    await chat("MISS");
    await waitForEntries(id, 1);
    await chat("HIT");
    await page.goto(home);
    await text("50%");
    await page.getByText("Costs, bypasses and provider reuse").click();
    await text("0 of 1 avoided call");
    await snap("activity");
    const mixed = page.getByRole("row").filter({ has: link("mixed-search") });
    assert.match(await mixed.innerText(), /Varies by target/);
    await link("Edit caching for mixed-search").click();
    await text("Live search · No cache reuse");
    await text("Varies by target");
    await snap("search");
    await page.goto(home);
    await link("Edit caching for nested").click();
    await text("Varies by target");
    await snap("nested");
    await page.goto(connection);
    await button("Delete cache Articles").click();
    await by("link", "summarize", dialog).waitFor();
    assert.equal(await by("button", "Delete cache", dialog).count(), 0);
    await by("button", "Cancel", dialog).click();
    await snap("connection-mobile", 390);
    await confirm("Clear Articles?", "Clear cache");
    await text("No cached responses.");
    await chat("MISS");

    // Each Send still gets its own saved turn. Only identical steps can hit.
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(base + "/aliases/summarize");
    await link("Open Playground").click();
    await page.locator('.pg-model [data-value="summarize"]').first().waitFor();
    const prompt = by("textbox", "Prompt");
    const metric = (key) =>
      page.locator('.pg-foot [data-metric="' + key + '"]');
    const firstPrompt = "Give me a summary";
    async function turn(number, expected, content, action = "Send message") {
      if (content) await prompt.fill(content);
      const sent = page.waitForResponse(
        (r) =>
          r.request().method() === "POST" &&
          r.url().endsWith("/api/workspace/playground/chat"),
      );
      await button(action).click();
      const response = await sent;
      assert.equal(response.headers()["x-ai-cache-status"], expected);
      if (number !== 1) await text("Turn " + number + " of " + number);
      await metric("Cache").waitFor();
      assert((await metric("Cache").innerText()).includes(expected));
      if (expected === "HIT")
        assert.match(await metric("Tokens").innerText(), /\b0$/);
      return response.request().postDataJSON().request;
    }
    const first = await turn(1, "MISS", firstPrompt);
    await waitForEntries(id, 2);
    assert.deepEqual(await turn(2, "HIT", firstPrompt), first);
    await snap("playground");
    const next = await turn(3, "MISS", "Use the revised document");
    assert.equal(next.messages.length, 3);
    const again = await turn(4, "MISS", firstPrompt);
    assert.equal(again.messages.length, 5);
    await waitForEntries(id, 4);
    assert.deepEqual(await turn(5, "HIT", firstPrompt), again);
    await page.reload();
    await text("Turn 5 of 5");
    await button("Repeat turn").waitFor();
    assert.match(await metric("Cache").innerText(), /HIT/);
    await snap("playground-mobile", 390);
    await snap("playground-small", 320);
    assert.deepEqual(await turn(6, "BYPASS", null, "Regenerate"), again);
    assert.match(await metric("Cache").innerText(), /fresh/i);
    assert.deepEqual(await turn(7, "HIT", null, "Repeat turn"), again);
    for (let i = 6; i >= 2; --i) {
      await link("Previous turn").click();
      await text("Turn " + i + " of 7");
    }
    assert.deepEqual(await turn(8, "HIT", null, "Repeat turn"), first);
    await prompt.fill(firstPrompt);
    await button("Send as follow-up").waitFor();
    await snap("playground-repeat", 390);
    const followUp = await turn(9, "MISS", null, "Send as follow-up");
    assert.equal(followUp.messages.length, 3);
    assert.equal(followUp.messages.at(-1).content, firstPrompt);
    await page.setViewportSize({ width: 1440, height: 900 });
    await button("Generation settings").click();
    await input("Temperature").fill("0.3");
    await prompt.fill(firstPrompt);
    assert.equal(await button("Send as follow-up").count(), 0);
    const edited = await turn(10, "MISS");
    assert.equal(edited.messages.length, 5);
    assert.equal(edited.temperature, 0.3);
    await waitForEntries(id, 6);
    const viewed = [];
    page.on("request", (r) => {
      if (/\/entries\/[a-f0-9]{32}$/.test(r.url())) viewed.push(r.url());
    });
    await page.goto(connection);
    const entries = by("table", "Cached responses");
    const view = by("button", "View answer", entries);
    await view.first().waitFor();
    assert.equal(await view.count(), 6);
    const content = await entries.innerText();
    assert.match(content, /API/);
    assert.doesNotMatch(content, /Give me a summary|A reply|Browser test/);
    const source = by("link", "Playground · Turn 1", entries);
    await source.waitFor();
    const firstRow = entries
      .getByRole("row")
      .filter({ has: link("Playground · Turn 1") });
    await by("cell", "2", firstRow).waitFor();
    await snap("entries");
    assert.equal(viewed.length, 0);
    await by("button", "View answer", firstRow).click();
    await text("A reply 🦊");
    assert.equal(viewed.length, 1);
    await snap("answer");
    await snap("answer-mobile", 320);
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    await snap("entries-mobile", 390);
    await snap("entries-small", 320);
    await page.setViewportSize({ width: 1440, height: 900 });
    await by("button", "View answer", firstRow).click();
    await text("A reply 🦊");
    assert.equal(viewed.length, 2);
    await page.keyboard.press("Escape");
    await source.click();
    await text("Turn 1 of 10");

    for (let i = 0; i < 5; i++) await chat("MISS", "More results " + i);
    await waitForEntries(id, 11);
    await page.goto(connection);
    await text("1–10 of 11");
    await button("Next page").click();
    await text("11–11 of 11");
    assert.equal(await view.count(), 1);
    await view.first().click();
    await text("A reply 🦊");
    await page.keyboard.press("Escape");
    const search = input("Search cached responses");
    await search.fill("Playground");
    await source.waitFor();
    assert.equal(await view.count(), 5);
    await search.fill("A reply");
    await text("No matching cached responses.");
    await search.fill("");
    await text("1–10 of 11");
    assert.equal(viewed.length, 3);
    await view.first().click();
    await text("<b>Plain text</b> & **Markdown**");
    assert.equal(await dialog.locator("b").count(), 0);
    await page.keyboard.press("Escape");
    await button("Next page").click();
    await text("11–11 of 11");
    await confirm("Clear Articles?", "Clear cache");
    await text("No cached responses.");
    assert.equal(await view.count(), 0);
    assert.equal(viewed.length, 4);
    await page.goto(home);
    await link("Account defaults").click();
    await page.waitForURL(origin + orgPath + "/caching");
    await set("Provider prompt caching", "Off");
    await snap("account");
    await snap("account-mobile", 320);
    await button("Save defaults").click();
    await text("Account defaults saved.");
    await page.goto(home);
    await text("Disabled by account");
    await link("Edit caching for summarize").click();
    await pick("Cache connection", "inherit");
    await saveAlias();
    await page.goto(connection);
    await button("Make Articles the default").click();
    await text("Workspace default");
    await confirm("Delete cache Articles", "Switch to Local and delete");
    await page.waitForURL(home);
    await text("Local");
    assert.equal(await link("Articles").count(), 0);
    await button("Delete cache Local").click();
    await by("link", "Add cache", dialog).waitFor();
    await by("button", "Cancel", dialog).click();
    assert.deepEqual(errors, []);
    await coverage?.finish();
  } catch (e) {
    console.error(errors, page.url(), await page.locator("body").innerText());
    throw e;
  } finally {
    await browser.close();
  }
}

run(JSON.parse(readFileSync(0, "utf8"))).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
