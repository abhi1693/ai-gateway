const { test, expect } = require("./screen.cjs");
const { unmeteredActivity } = require("./app-data.ts");

const step = (page) => page.locator('.setup [aria-current="step"]');
const provider = {
  provider_id: "openai",
  provider_name: "OpenAI",
  base_url: "https://api.openai.com/v1",
  concurrency: 8,
  has_key: true,
  oauth: null,
  video_generation: null,
};
const token = {
  created: 1,
  id: "a".repeat(32),
  last_used: null,
  name: "App",
  pending: false,
  policy: {},
  project: "app",
  requests: 0,
  status: "active",
  unreported: 0,
  used: 0,
};

test.beforeEach(async ({ app, page }) => {
  await page.route("**/api/workspace/activity?*", (route) =>
    route.fulfill({ json: unmeteredActivity() }),
  );
  app.data.answered = false;
  app.data.subscriptions = [];
});

test("setup offers one next action and follows real progress", async ({
  app,
  page,
}) => {
  const catalog = app.data.provider_catalog;
  catalog.push(
    ...catalog.slice(0, 3).map((item) => ({
      ...item,
      name: "Extra " + item.name,
      id: "extra-" + item.id,
    })),
  );
  await app.open("/setup");
  await expect(
    page.getByRole("heading", { name: "Choose a provider" }),
  ).toBeVisible();
  await expect(page.getByText("No activity in this period")).toHaveCount(0);
  await expect(step(page)).toContainText("Connect a provider account");
  await expect(page.getByRole("navigation")).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Browse all providers" }),
  ).toBeVisible();

  const extra = page.getByRole("link", { name: /Extra xAI/ });
  await expect(extra).toHaveCount(0);
  await app.button("Browse all providers").click();
  await expect(extra).toBeVisible();
  app.data.providers = { main: provider };
  await page.evaluate(() =>
    window.dispatchEvent(new Event("visibilitychange")),
  );
  await expect(page.locator(".setup")).toHaveCount(0);
  await expect(page.locator(".usage-report")).toBeVisible();
});

test("a token without a provider still starts with the provider", async ({
  app,
  page,
}) => {
  app.data.tokens = [token];
  await app.open("/setup");
  await expect(step(page)).toHaveCount(1);
  await expect(step(page)).toContainText("Connect a provider account");
  await expect(page.getByRole("searchbox")).toBeVisible();
});

test("an existing subscription finishes setup without a token", async ({
  app,
  page,
}) => {
  app.data.subscriptions = ["personal"];
  await app.open("/setup");
  await expect(page).toHaveURL(/\/overview$/);
  await expect(page.locator(".usage-report")).toBeVisible();
  await expect(page.getByRole("link", { name: "Resume setup" })).toHaveCount(0);
});
test("members see who can finish setup instead of actions they lack", async ({
  app,
  page,
}) => {
  app.setRole("member");
  await app.open("/setup");
  await expect(
    page.getByText("Ask an owner or admin to connect a provider account"),
  ).toBeVisible();
  await expect(page.locator(".setup a")).toHaveCount(0);
  app.data.providers = { main: provider };
  app.data.tokens = [token];
  await page.reload();
  await expect(
    page.getByRole("link", { name: "Open Playground" }),
  ).toBeVisible();
});

for (const [width, height] of [
  [320, 640],
  [390, 844],
  [1440, 900],
])
  test(`setup fits a ${width}px screen`, async ({ app, page }) => {
    await page.setViewportSize({ width, height });
    await app.open("/setup");
    await expect(page.getByRole("searchbox")).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - innerWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
    if (process.env.BROWSER_ARTIFACTS)
      await page.screenshot({
        path: `${process.env.BROWSER_ARTIFACTS}/setup-${width}.png`,
        fullPage: true,
      });
  });

test("choose an available provider and go directly to its connection form", async ({
  app,
  page,
}) => {
  app.data.provider_catalog[2].methods = [];
  await app.open("/setup");
  const setup = page.getByRole("main");
  await expect(setup.getByRole("link", { name: /xAI/ })).toHaveCount(0);
  await expect(setup.getByRole("searchbox")).toBeVisible();
  await expect(app.button("Browse all providers")).toHaveCount(0);
  const search = setup.getByRole("searchbox", { name: "Search providers" });
  await search.fill("missing");
  await expect(setup.getByText("No matching providers.")).toBeVisible();
  await search.fill("OPENAI");
  await expect(setup.getByRole("link", { name: /Google Gemini/ })).toHaveCount(
    0,
  );
  await setup.getByRole("link", { name: /OpenAI/ }).click();
  await expect(page).toHaveURL(
    new RegExp(app.workspaceRoot + "/setup[?]provider=openai$"),
  );
  await expect(
    page.getByRole("heading", { name: "Connect OpenAI" }),
  ).toBeVisible();
  await page.getByRole("button", { name: /API key/ }).click();
  await expect(page.locator("input[name=key]")).toBeVisible();
});

test("setup explains when no providers are available", async ({
  app,
  page,
}) => {
  app.data.provider_catalog = [];
  await app.open("/setup");
  await expect(
    page.getByText("No providers are available for this workspace."),
  ).toBeVisible();
  await expect(
    page.getByRole("searchbox", { name: "Search providers" }),
  ).toHaveCount(0);
});

test("mobile setup keeps both stages readable above the provider choices", async ({
  app,
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await app.open("/setup");
  const progress = page.getByRole("list", { name: "Workspace setup" });
  for (const label of ["Organization", "Provider"])
    await expect(progress.getByText(label, { exact: true })).toBeInViewport();
  await expect(page.getByRole("link", { name: /OpenAI/ })).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
});

test("skip, resume and dismiss setup without losing access to Overview", async ({
  page,
  app,
}) => {
  await app.open("/setup");
  const skip = page.getByRole("link", { name: "Skip for now" });
  await expect(skip).toBeVisible();
  await skip.click();
  await expect(
    page.getByRole("heading", { name: "Overview", exact: true }),
  ).toBeVisible();
  await expect(page.locator(".usage-report")).toBeVisible();
  const resume = page.getByRole("link", { name: "Resume setup" });
  await resume.click();
  await expect(page.getByRole("searchbox")).toBeVisible();
  await skip.click();
  await page.getByRole("button", { name: "Dismiss setup" }).click();
  await expect(resume).toHaveCount(0);
  await page.reload();
  await expect(page.locator(".usage-report")).toBeVisible();
  await expect(resume).toHaveCount(0);
});

test("connecting opens Overview without creating a token or sending a request", async ({
  app,
  page,
}) => {
  const unexpected = [];
  page.on("request", (request) => {
    if (/\/api\/workspace\/(tokens|playground)/.test(request.url()))
      unexpected.push(request.url());
  });
  await page.route("**/api/workspace/providers/openai", (route) => {
    expect(route.request().postDataJSON().api_key).toBe("synthetic-only");
    expect(route.request().postDataJSON().concurrency ?? 8).toBe(8);
    app.data.providers = { openai: provider };
    return route.fulfill({ json: { revision: ++app.data.revision } });
  });
  await app.open("/setup?provider=openai");
  await page.getByRole("button", { name: /API key/ }).click();
  await page.locator("input[name=key]").fill("synthetic-only");
  await app.button("Connect OpenAI").click();
  await expect(page).toHaveURL(/\/overview$/);
  await expect(page.locator(".usage-report")).toBeVisible();
  await expect(page.getByRole("link", { name: "Resume setup" })).toHaveCount(0);
  expect(unexpected).toEqual([]);
});
for (const connected of [true, false]) {
  test(
    "external approval reaches the correct step after " +
      (connected ? "success" : "cancellation"),
    async ({ app, page }) => {
      const { authorization, oauthAccount } = require("./app-data.ts");
      await page.route("**/openrouter/openrouter/login", (route) =>
        route.fulfill({ json: authorization }),
      );
      await page.route(authorization.url, (route) =>
        route.fulfill({ body: "Authorize", contentType: "text/html" }),
      );
      await app.open("/setup?provider=openrouter");
      await page.getByRole("button", { name: /OAuth/ }).click();
      await app.button("Continue with OpenRouter").click();
      await expect(page).toHaveURL(authorization.url);
      if (connected)
        app.data.providers = { openrouter: oauthAccount("openrouter") };
      await app.open(
        "/providers/connections" +
          (connected
            ? "/provider-openrouter?oauth=connected"
            : "?oauth=openrouter_failed"),
      );
      if (connected) await expect(page).toHaveURL(/\/overview$/);
      else
        await expect(page.getByRole("main").getByRole("alert")).toContainText(
          "Authorization failed",
        );
    },
  );
}

for (const width of [320, 390, 1440, 1882])
  test(
    "provider setup stays aligned through both methods at " + width,
    async ({ app, page }) => {
      await page.setViewportSize({ width, height: 844 });
      await app.open("/setup?provider=openai");
      const title = page.getByRole("heading", {
        name: "Connect OpenAI",
        level: 1,
      });
      await expect(title).toBeVisible();
      const capture = async (stage) => {
        await expect(step(page)).toContainText("Connect a provider account");
        await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
        ).toBe(width);
        const bounds = await title.evaluate((el) => {
          const range = document.createRange();
          range.selectNodeContents(el);
          return range.getBoundingClientRect().toJSON();
        });
        expect(Math.abs(bounds.x + bounds.width / 2 - width / 2)).toBeLessThan(
          12,
        );
        if (process.env.BROWSER_ARTIFACTS)
          await page.screenshot({
            path:
              process.env.BROWSER_ARTIFACTS +
              "/" +
              stage +
              "-" +
              width +
              ".png",
            fullPage: true,
          });
      };
      await capture("methods");
      await page.getByRole("button", { name: /API key/ }).click();
      await expect(page.locator("input[name=key]")).toBeVisible();
      await expect(page.getByLabel("Concurrent requests")).not.toBeVisible();
      await capture("key");
      await expect(page.getByText("Advanced settings")).toHaveCount(0);
      await app.button("Change method").click();
      await page.getByRole("button", { name: /OAuth/ }).click();
      await expect(app.button("Continue with ChatGPT")).toBeVisible();
      await expect(page.getByText("Advanced settings")).toHaveCount(0);
      await capture("oauth");
      await app.button("Change method").click();
      await page.getByRole("link", { name: "Choose another provider" }).click();
      await expect(page.getByRole("searchbox")).toBeVisible();
    },
  );

test("provider selection follows organization creation with a compact top margin", async ({
  app,
  page,
}) => {
  await page.setViewportSize({ width: 1917, height: 906 });
  await app.open("/setup");
  const heading = page.getByRole("heading", { name: "Choose a provider" });
  await expect(heading).toBeVisible();
  expect((await heading.boundingBox()).y).toBeLessThan(180);
  await expect(step(page)).toContainText("2Provider");
  if (process.env.BROWSER_ARTIFACTS)
    await page.screenshot({
      path: process.env.BROWSER_ARTIFACTS + "/provider-step.png",
    });
});
