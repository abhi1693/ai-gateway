const { choose: pickOption } = require("./combobox.cjs");
// Invoked by the PostgreSQL browser test using a disposable session.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

async function run({
  origin,
  organization,
  workspace,
  cookies,
  trace,
  request,
}) {
  const orgPath = "/o/" + organization;
  const site = origin + orgPath + "/w/" + workspace;
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  let page;
  try {
    const context = await browser.newContext();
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
    page = await context.newPage();
    const coverage = await require("./coverage.cjs")(page, "monitoring");
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.name));
    page.on("response", (r) => {
      const path = new URL(r.url()).pathname;
      if (r.status() >= 400 && path !== "/favicon.ico")
        errors.push(r.status() + " " + path);
    });
    const link = (name) => page.getByRole("link", { name, exact: true });
    const select = (name, key) =>
      pickOption(page.getByRole("combobox", { name, exact: true }), key);
    await page.clock.install();
    let activities = 0,
      lists = 0,
      details = 0;
    // Vary only the reported totals and labels on the second and later responses.
    // Real session, permissions, pagination and other fields come from PostgreSQL.
    await page.route(
      /\/api\/(workspace|account)\/(activity|logs)\b/,
      async (route) => {
        const req = route.request();
        const url = new URL(req.url());
        if (url.origin !== origin) return route.abort();
        if (!req.headers()["x-csrf-token"]) errors.push("unbound request");
        const response = await route.fetch();
        const data = await response.json();
        if (url.pathname.endsWith("/activity")) {
          activities++;
          if (activities > 1) data.current.tokens = 20 + activities;
        } else if (url.pathname.endsWith("/logs")) {
          lists++;
          if (lists > 1) data.items[0].token_label = "Notebook " + lists;
        } else if (!url.pathname.endsWith("/choices")) details++;
        await route.fulfill({ response, json: data });
      },
    );
    await page.goto(site + "/overview");
    await page
      .getByRole("heading", { name: "Overview", exact: true })
      .waitFor();
    await page
      .locator(".activity-metric")
      .getByText("20", { exact: true })
      .waitFor();
    const visibility = async (value) =>
      page.evaluate((value) => {
        Object.defineProperty(document, "visibilityState", {
          value,
          configurable: true,
        });
        document.dispatchEvent(
          new Event("visibilitychange", { bubbles: true }),
        );
      }, value);
    await page.clock.fastForward(10_100);
    await page
      .locator(".activity-metric")
      .getByText("22", { exact: true })
      .waitFor();
    await visibility("hidden");
    await page.clock.fastForward(21_000);
    assert.equal(activities, 2);
    await visibility("visible");
    await page
      .locator(".activity-metric")
      .getByText("23", { exact: true })
      .waitFor();
    await link("View logs").click();
    await page
      .locator(".job-status")
      .filter({ hasText: "Recovered" })
      .first()
      .waitFor();
    await page.locator(".log-filters summary").first().click();
    const record = link("Open trace " + trace);
    await record.waitFor();
    await select("Requested target", "studio");
    await select("Model", "m");
    await page.locator(".log-filters summary").first().click();
    await page.locator(".log-filters summary").first().click();
    await page.clock.fastForward(5_100);
    await page.getByText("Notebook 2", { exact: true }).waitFor();
    assert.equal(
      await page
        .getByRole("combobox", { name: "Model", exact: true })
        .inputValue(),
      "m",
    );
    await page.getByText("More filters", { exact: true }).click();
    await select("Provider account", "solo");
    await select("Schema attempt", "invalid");
    await select("Response", "false");
    await page
      .getByRole("button", { name: "Apply filters", exact: true })
      .click();
    await page.waitForURL(/validation=invalid/);
    await record.click();
    await page.getByText("Timeline", { exact: true }).waitFor();
    const refresh = page.waitForResponse((r) =>
      new URL(r.url()).pathname.endsWith("/logs/" + trace),
    );
    await page.clock.fastForward(30_500);
    await refresh;
    assert.equal(details, 2);
    assert.equal(
      await page
        .getByRole("dialog")
        .getByLabel("Trace ID", { exact: true })
        .inputValue(),
      trace,
    );
    await page
      .getByRole("dialog")
      .getByText("Rejected", { exact: true })
      .waitFor();
    await page.getByRole("button", { name: "Close request details" }).click();
    await record.waitFor();
    const lookup = page.getByLabel("Trace or request ID");
    await lookup.fill(request);
    await lookup.press("Enter");
    await page.waitForURL(/request_id=/);
    await record.waitFor();
    await page.goto(origin + orgPath + "/activity");
    await page.getByRole("heading", { name: "Top API tokens" }).waitFor();
    const count = activities;
    await page.clock.fastForward(10_100);
    await page
      .locator(".activity-metric")
      .getByText(String(21 + count), { exact: true })
      .waitFor();
    await page.goto(origin + orgPath + "/logs");
    await record.waitFor();
    const previous = lists;
    await page.clock.fastForward(5_100);
    await page
      .getByRole("cell", {
        name: new RegExp(String.raw`^Notebook ${previous + 1}\b`),
      })
      .waitFor();
    await page.goto(site + "/overview?view=usage&period=30d");
    const totals = page.locator(".usage-totals");
    await totals.getByText("20", { exact: true }).waitFor();
    assert.equal(await totals.locator("dd").first().innerText(), "1");
    assert.equal(await totals.locator("dd").nth(1).innerText(), "2");
    await page.getByRole("button", { name: "Filters", exact: true }).click();
    await select("Model", "m");
    await page.getByRole("button", { name: "Apply filters" }).click();
    await totals.getByText("10", { exact: true }).waitFor();
    await page.locator('a[href*="/logs/' + trace + '"]').click();
    assert.equal(
      await page.getByLabel("Trace ID", { exact: true }).inputValue(),
      trace,
    );
    assert.deepEqual(errors, []);
    await coverage?.finish();
  } finally {
    await page?.unrouteAll({ behavior: "wait" });
    await browser.close();
  }
}
run(JSON.parse(readFileSync(0, "utf8"))).catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
