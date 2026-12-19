// Invoked by the PostgreSQL browser test using a disposable session.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

async function run({ origin, cookies, trace, request }) {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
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
    const page = await context.newPage();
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
      page.getByRole("combobox", { name, exact: true }).selectOption(key);
    await page.goto(origin + "/monitoring");
    await link("Recovered").waitFor();
    await page
      .locator(".monitor-stats")
      .getByText("20", { exact: true })
      .waitFor();
    await link("Recovered").click();
    const record = link("Open trace " + trace);
    await record.waitFor();
    await select("Requested target", "route/studio");
    await page.getByLabel("Model", { exact: true }).fill("m");
    await page.getByText("More filters", { exact: true }).click();
    await select("Connection", "solo");
    await select("Schema attempt", "invalid");
    await select("Response", "false");
    await page
      .getByRole("button", { name: "Apply filters", exact: true })
      .click();
    await page.waitForURL(/validation=invalid/);
    await record.click();
    await page.getByText("Timeline", { exact: true }).waitFor();
    await page.getByText("Rejected", { exact: true }).waitFor();
    await link("Back to requests").click();
    await record.waitFor();
    const lookup = page.getByLabel("Trace or request ID");
    await lookup.fill(request);
    await lookup.press("Enter");
    await page.waitForURL(/request_id=/);
    await record.waitFor();
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
run(JSON.parse(readFileSync(0, "utf8"))).catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
