const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { chromium } = require("playwright");
const { choose } = require("./combobox.cjs");
const checkPageSpacing = require("./page-spacing.cjs");

async function run({ origin, workspace, cookies, token }) {
  const base = origin + "/w/" + workspace;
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
  async function chat(expected) {
    const reply = await context.request.post(origin + "/v1/chat/completions", {
      headers: { Authorization: "Bearer " + token },
      data: {
        model: "summarize",
        messages: [{ role: "user", content: "Browser test" }],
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
    await chat("HIT");
    await page.goto(home);
    await text("50%");
    await page.getByText("Costs, bypasses and provider reuse").click();
    await text("0 of 1 avoided call");
    await snap("activity");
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
    await chat("MISS");
    await page.goto(home);
    await link("Account defaults").click();
    await page.waitForURL(origin + "/account/caching");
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
