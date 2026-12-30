const { test, expect } = require("./screen.cjs");
const { choose } = require("./combobox.cjs");
const { usageReport, usageCell } = require("./usage-data.ts");
const route = "**/api/workspace/usage*";

test("workspace usage shows an empty report and keeps filters reachable", async ({
  page,
  app,
}) => {
  await page.route(route, (r) =>
    r.fulfill({ json: usageReport({ total: usageCell(null, 0, null) }) }),
  );
  await app.open("/overview?view=usage");
  await expect(app.button("Usage")).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByText("No matching provider calls")).toBeVisible();
  await expect(app.button("Filters")).toBeVisible();
});

for (const width of [1440, 390]) {
  test(
    "explore model spend and apply project filters at " + width,
    async ({ page, app }) => {
      await page.setViewportSize({ width, height: 900 });
      const sent = [];
      await page.route(route, (r) => {
        const q = new URL(r.request().url()).searchParams;
        sent.push(q);
        return r.fulfill({
          json: usageReport(
            q.has("project") ? { total: usageCell(null, 280000, "15.20") } : {},
          ),
        });
      });
      await app.open("/overview?view=usage&period=30d");
      await expect(
        page.getByRole("heading", { name: "Tokens by model" }),
      ).toBeVisible();
      await expect(
        page.getByText("Cost per active Playground user"),
      ).toBeVisible();
      expect(sent[0].get("period")).toBe("30d");
      if (process.env.USAGE_CAPTURE) {
        await page.screenshot({
          path: process.env.USAGE_CAPTURE + "/" + width + ".png",
          fullPage: true,
        });
        if (width === 1440)
          await page.screenshot({
            path: process.env.USAGE_CAPTURE + "/usage.png",
            clip: { x: 225, y: 120, width: 1200, height: 645 },
          });
      }
      const metric = page.getByRole("group", { name: "Usage metric" });
      await metric.getByText("Costs").click();
      await expect(
        page.getByRole("heading", { name: "Costs by model" }),
      ).toBeVisible();
      await app.button("Filters").click();
      await choose(
        page.getByRole("combobox", { name: "Project", exact: true }),
        "engineering",
      );
      await app.button("Apply filters").click();
      await expect(page.locator(".usage-totals")).toContainText("$15.20");
      expect(sent.at(-1).get("project")).toBe("engineering");
      await app.button("Clear filters").click();
      await expect(page.locator(".usage-totals")).toContainText("$32.40");
      await choose(
        page.getByRole("combobox", { name: "Rows", exact: true }),
        "model",
      );
      await expect.poll(() => sent.at(-1).get("rows")).toBe("model");
      await app.button("Chart").click();
      await expect(
        page.getByRole("region", { name: "Usage breakdown" }),
      ).toHaveCount(0);
      await app.button("Table").click();
      await expect(
        page.getByRole("region", { name: "Usage breakdown" }),
      ).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(width);
      await expect(page.locator('a[href*="/logs/"]').first()).toHaveAttribute(
        "href",
        /\/logs\/f{32}/,
      );
      await app.button("a".repeat(32)).click();
      await expect.poll(() => sent.at(-1).get("chat_id")).toBe("a".repeat(32));
    },
  );
}
test("breakdown CSV preserves missing prices and escapes formula-like labels", async ({
  page,
  app,
}) => {
  await page.route(route, (r) =>
    r.fulfill({
      json: usageReport({ cells: [usageCell('=x,"test"', 10, null)] }),
    }),
  );
  await app.open("/overview?view=usage");
  const saving = page.waitForEvent("download");
  await app.button("Export CSV").click();
  const file = await saving;
  const csv = await require("node:fs/promises").readFile(
    await file.path(),
    "utf8",
  );
  expect(csv).toContain('"\'=x,""test"""');
  expect(csv).toContain(",,,1,0");
});

test("daily chart preserves UTC order, incomplete data and request paging", async ({
  page,
  app,
}) => {
  const sent = [];
  await page.route(route, (r) => {
    const params = new URL(r.request().url()).searchParams;
    sent.push(params);
    return r.fulfill({
      json: usageReport({
        more: !params.has("page"),
        total: usageCell(null, 100, null),
        truncated: true,
        cells: [
          { ...usageCell("alpha", 80, "2"), column: "2026-12-29" },
          { ...usageCell("beta", 20, null), column: "2026-12-28" },
        ],
      }),
    });
  });
  await app.open("/overview?view=usage");
  await expect(app.button("Export CSV")).toBeDisabled();
  await app.button("Chart").click();
  const chart = page.getByRole("figure", { name: "Usage over time" });
  await expect(chart).toBeVisible({ timeout: 3000 });
  await expect(chart.getByRole("button").first()).toHaveAccessibleName(
    /2026-12-28/,
  );
  const next = page
    .getByRole("region", { name: "Request history" })
    .getByRole("button", { name: "Next page" });
  await next.click();
  await expect.poll(() => sent.at(-1).get("page")).toBe("2");
  await expect(next).toBeDisabled();
  await choose(
    page.getByRole("combobox", { name: "Traffic", exact: true }),
    "evaluation",
  );
  await expect.poll(() => sent.at(-1).get("mode")).toBe("evaluation");
  expect(sent.at(-1).get("page")).toBe("1");
});

test("usage recovers after a failed request and displays a wide breakdown without dropping dates", async ({
  app,
  page,
}) => {
  let error = true;
  await page.route(route, (r) =>
    error
      ? r.fulfill({ status: 503, json: { detail: "Temporarily unavailable" } })
      : r.fulfill({
          json: usageReport({
            cells: Array.from({ length: 14 }, (_, i) => ({
              ...usageCell("openai", 100, "0.15"),
              column: "2026-12-" + (i + 10),
            })),
          }),
        }),
  );
  await app.open("/overview?view=usage");
  await expect(app.button("Retry")).toBeVisible();
  error = false;
  await app.button("Retry").click();
  const region = page.getByRole("region", { name: "Usage breakdown" });
  await expect(region.getByText("2026-12-10")).toBeVisible();
  await region.getByRole("button", { name: "Next page" }).click();
  await expect(region.getByText("2026-12-23")).toBeVisible();
  await choose(page.getByRole("combobox", { name: "Usage period" }), "7d");
  await expect(page).toHaveURL(/period=7d/);
  await app.button("Refresh usage").click();
  await expect(app.button("Refresh usage")).toBeEnabled();
});

test("billing users cannot open usage by URL", async ({ app, page }) => {
  app.setRole("billing");
  await app.open("/overview?view=usage");
  await expect(page.getByText(/Your role only allows/)).toBeVisible();
  await expect(app.button("Usage")).toHaveCount(0);
});

test("a project named Personal stays distinct from unassigned personal calls", async ({
  app,
  page,
}) => {
  await page.route(route, (r) =>
    r.fulfill({
      json: usageReport({
        cells: [
          { ...usageCell("_personal", 250, "1"), column: "2026-12-01" },
          { ...usageCell("Personal", 100, "2"), column: "2026-12-01" },
        ],
      }),
    }),
  );
  await app.open("/overview?view=usage");
  await choose(
    page.getByRole("combobox", { name: "Rows", exact: true }),
    "project",
  );
  const grid = page.getByRole("region", { name: "Usage breakdown" });
  await expect(grid.getByText("250", { exact: true })).toBeVisible({
    timeout: 2500,
  });
  await expect(grid.getByText("100", { exact: true })).toBeVisible();
});

test("enter Usage from Summary without requesting receipts until the tab opens", async ({
  app,
  page,
}) => {
  const { unmeteredActivity } = require("./app-data.ts");
  let reports = 0;
  await page.route("**/api/workspace/activity*", (r) =>
    r.fulfill({ json: unmeteredActivity() }),
  );
  await page.route(route, (r) => {
    reports++;
    return r.fulfill({ json: usageReport() });
  });
  await app.open("/overview?period=7d");
  await expect(app.button("Summary")).toHaveAttribute("aria-pressed", "true");
  expect(reports).toBe(0);
  await app.button("Usage").focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Tokens by project")).toBeVisible();
  await expect(page).toHaveURL(/period=7d.*view=usage/);
  expect(reports).toBe(1);
});
