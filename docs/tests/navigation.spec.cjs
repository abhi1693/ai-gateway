const { test, expect } = require("./coverage.cjs");

test("navigation tabs open their landing pages", async ({ page }) => {
  await page.goto("./");
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav.getByRole("link", { name: /^(Documentation|Providers|API Reference|Compare)$/ })).toHaveText([
    "Documentation", "Providers", "API Reference", "Compare",
  ]);
  for (const [name, path] of [
    ["Providers", /\/ai-gateway\/providers\/?$/],
    ["API Reference", /\/ai-gateway\/api-reference\/?$/],
    ["Compare", /\/ai-gateway\/compare\/?$/],
    ["Documentation", /\/ai-gateway\/$/],
  ]) {
    await nav.getByRole("link", { name, exact: true }).click();
    await expect(page).toHaveURL(path);
    await expect(page.getByRole("article")).toBeVisible();
  }
});

test("the brand and API Reference fit at the desktop breakpoint", async ({ page }) => {
  await page.setViewportSize({ width: 997, height: 800 });
  await page.goto("./api-reference/");
  const nav = page.getByRole("navigation", { name: "Main" });
  const tab = nav.getByRole("link", { name: "API Reference", exact: true });
  await expect(tab).toBeInViewport({ ratio: 1 });
  await page.evaluate(() => document.fonts.ready);
  expect(await tab.evaluate((link) => {
    const range = document.createRange();
    range.selectNodeContents(link.firstChild);
    return range.getClientRects().length;
  })).toBe(1);
  expect(await nav.locator(".navbar__title").evaluate(
    (title) => title.scrollWidth <= title.clientWidth,
  )).toBe(true);
});

test("desktop search shows the entire match before keyboard selection", async ({
  page,
}) => {
  await page.goto("./");
  const input = page.getByLabel("Search", { exact: true });
  await input.click();
  await input.pressSequentially("providers");
  const result = page
    .getByRole("option")
    .filter({ hasText: "Providers" })
    .first();
  await expect(result).toBeInViewport({ ratio: 1 });
  await input.press("Enter");
  await expect(
    page.getByRole("heading", { name: "Providers", exact: true }),
  ).toBeInViewport();
});

test.describe("touch navigation", () => {
  test.use({ hasTouch: true, viewport: { width: 320, height: 720 } });
  test("the main menu opens API Reference and its request guide", async ({ page }) => {
    await page.goto("./providers/");
    await page.getByRole("button", { name: "Toggle navigation bar" }).tap();
    const menu = page.locator(".navbar-sidebar");
    await menu.getByRole("button", { name: /Back to main menu/ }).tap();
    await menu.getByRole("link", { name: "API Reference", exact: true }).tap();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("API Reference");
    const article = page.getByRole("article");
    await expect(article).toContainText("GET /v1/models");
    await article.getByRole("link", { name: "Send an API request" }).tap();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Send an API request");
  });

  test("the mobile menu opens Getting Started with Quick Start visible", async ({ page }) => {
    await page.goto("./");
    await page.getByRole("button", { name: "Toggle navigation bar" }).tap();
    const menu = page.locator(".navbar-sidebar");
    await expect(menu.getByText("Getting Started", { exact: true })).toBeVisible();
    await menu.getByRole("link", { name: "Quick Start" }).tap();
    await page.getByRole("article").getByRole("link", { name: "Send an API request" }).tap();
    await page.getByRole("tab", { name: "Python" }).tap();
    await expect(page.getByRole("tabpanel")).toContainText("python3 chat.py");
  });

  test("search leaves enough room for the brand on a narrow screen", async ({
    page,
  }) => {
    await page.goto("./");
    const search = page.getByLabel("Search", { exact: true });
    await search.tap();
    await search.fill("providers");
    await expect(page.getByRole("listbox")).toBeInViewport({ ratio: 1 });
    const brand = page
      .getByRole("navigation", { name: "Main" })
      .getByRole("link", { name: "AI Gateway", exact: true });
    const bounds = await brand.boundingBox();
    expect(bounds.x + bounds.width).toBeLessThanOrEqual(
      (await search.boundingBox()).x,
    );
  });
});

test("Documentation opens Quick Start under Getting Started", async ({ page }) => {
  await page.goto("./");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Quick Start");
  const sidebar = page.getByRole("complementary");
  await expect(sidebar.getByText("Getting Started", { exact: true })).toBeVisible();
  await expect(sidebar.getByRole("link").first()).toHaveText("Quick Start");
  const article = page.getByRole("article");
  await page.getByRole("button", { name: /^Server:/ }).click();
  await page.getByRole("button", { name: /^Local/ }).click();
  const install = article.locator("pre").first();
  await expect(install).toContainText("git clone");
  await expect(install).toContainText("bash docs/quickstart.sh");
  await expect(install).toContainText("docker compose up");
  await expect(article.getByRole("link", { name: "AI Gateway" })).toHaveAttribute(
    "href",
    "http://localhost:4501/",
  );
  await article.getByRole("link", { name: "Send an API request" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Send an API request");
  for (const name of ["Python", "TypeScript", "cURL"]) {
    await page.getByRole("tab", { name }).click();
    await expect(page.getByRole("tabpanel")).toContainText("/v1/chat/completions");
  }
});

test("Quick Start is searchable from Providers", async ({ page }) => {
  await page.goto("./providers/");
  const search = page.getByLabel("Search", { exact: true });
  await search.click();
  await search.pressSequentially("quick start");
  await expect(page.getByRole("option").first()).toContainText(/Quick\s+Start/i);
  await search.press("Enter");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Quick Start");
});

for (const width of [390, 1440]) {
  test(`Quick Start screenshots load within the article at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await page.goto("./");
    const article = page.getByRole("article");
    for (const name of [/organization name/i, /search providers/i, /provider accounts/i, /playground/i]) {
      const screenshot = article.getByRole("img", { name });
      await screenshot.evaluate((img) =>
        img.scrollIntoView({ block: "center", behavior: "instant" }),
      );
      await expect(screenshot).toBeInViewport({ ratio: 1 });
      await expect.poll(() => screenshot.evaluate((img) => img.naturalWidth)).toBeGreaterThan(0);
    }
  });
}

test("readers can find provider credentials and continue to setup", async ({ page }) => {
  await page.goto("./");
  const search = page.getByLabel("Search", { exact: true });
  await search.click();
  await search.pressSequentially("OpenRouter");
  await expect(page.getByRole("option").first()).toContainText(/OpenRouter/i);
  await search.press("Enter");
  await expect(page).toHaveURL(/\/providers\/openrouter\/?$/);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("OpenRouter");
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await expect(page).toHaveURL(/\/providers\/?(#.*)?$/);
  const article = page.getByRole("article");
  await expect(article.getByRole("row", { name: /OpenRouter/ })).toContainText("OAuth");
  await expect(article.getByRole("row", { name: /Google Gemini/ })).toContainText("API key");
  await article.getByRole("link", { name: "Quick Start" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Quick Start");
});

test("the provider overview explains the account naming rules once", async ({ page }) => {
  await page.goto("./providers/");
  const note = page.getByRole("article").locator(".alert--info").filter({ hasText: "codex" });
  await expect(note).toBeVisible();
  await expect(note).toContainText("48 letters, digits, hyphens or underscores");
  await expect(note).toContainText("unique within your workspace");
  await expect(note).toContainText("codex is reserved for internal routing");
});

test("provider connection options fit on a narrow screen", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await page.goto("./providers/");
  const tables = page.getByRole("table");
  await expect(tables.first()).toBeVisible();
  for (const table of await tables.all()) {
    expect(await table.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  }
});

for (const [provider, slug, keyLabel, keyUrl] of [
  ["Anthropic (Claude)", "anthropic", "Developer API key", "https://platform.claude.com/docs/en/manage-claude/api-keys"],
  ["DeepSeek", "deepseek", "DeepSeek API keys", "https://platform.deepseek.com/api_keys"],
  ["Fireworks AI", "fireworks", "Fireworks API keys", "https://app.fireworks.ai/settings/users/api-keys"],
  ["Google Gemini", "gemini", "Google AI Studio", "https://aistudio.google.com/apikey"],
  ["Groq", "groq", "Groq Console", "https://console.groq.com/keys"],
  ["Mistral AI", "mistral", "Mistral Studio", "https://console.mistral.ai/api-keys"],
  ["OpenAI", "openai", "OpenAI Platform", "https://platform.openai.com/api-keys"],
  ["OpenRouter", "openrouter", "OpenRouter Keys", "https://openrouter.ai/settings/keys"],
  ["Together AI", "together", "Together AI project keys", "https://api.together.ai/settings/projects/~current/api-keys"],
  ["xAI (Grok)", "xai", "xAI console", "https://console.x.ai/team/default/api-keys"],
  ["LM Studio", "lmstudio", "LM Studio API token", "https://lmstudio.ai/docs/developer/core/authentication"],
  ["Ollama", "ollama", "Ollama authentication", "https://docs.ollama.com/api/authentication"],
  ["vLLM", "vllm", "vLLM server settings", "https://docs.vllm.ai/en/stable/cli/serve/"],
]) {
  test(`${provider} guide covers account management and links to the Playground`, async ({ page }) => {
    await page.goto("./providers/");
    const article = page.getByRole("article");
    await article.getByRole("link", { name: provider }).click();
    await expect(page).toHaveURL((url) => url.pathname.replace(/\/$/, "").endsWith("/providers/" + slug));
    await expect(article.getByRole("heading", { level: 1 })).toHaveText(provider);
    await expect(article.getByRole("link", { name: keyLabel })).toHaveAttribute(
      "href",
      keyUrl,
    );
    await expect(article.getByRole("tab", { name: "First-time setup" })).toHaveCount(0);
    const naming = article.getByRole("list").filter({ hasText: "Add account" })
      .getByRole("listitem").filter({ hasText: "Account name" });
    await expect(naming).toBeVisible();
    await expect(article).not.toContainText("codex is reserved");
    await expect(article.locator(".alert--warning")).toContainText("Disconnect");
    for (const name of [
      /Test connection/i,
      /keep the saved key/i,
      /Default permissions/i,
      /Circuit breaker/i,
    ]) {
      const screenshot = article.getByRole("img", { name });
      await screenshot.scrollIntoViewIfNeeded();
      await expect.poll(() => screenshot.evaluate((img) => img.naturalWidth)).toBeGreaterThan(0);
    }
    await article.getByRole("link", { name: "Try the Playground" }).click();
    await expect(page).toHaveURL(/#try-the-playground$/);
  });
}

test("Gemini readers can follow OAuth through adding and editing an account", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("./providers/gemini/");
  const oauth = page.getByRole("tab", { name: "Google OAuth" });
  await oauth.first().click();
  await expect(oauth.last()).toHaveAttribute("aria-selected", "true");
  const panels = page.getByRole("tabpanel");
  await expect(panels.first()).toContainText("Google Cloud project ID");
  await expect(panels.last()).toContainText("Continue with Google");
  for (const name of [/Gemini OAuth form/, /Edit Gemini OAuth/]) {
    const image = panels.getByRole("img", { name });
    await image.scrollIntoViewIfNeeded();
    await expect.poll(() => image.evaluate((img) => img.naturalWidth)).toBeGreaterThan(0);
  }
  await page.getByRole("tab", { name: "API key" }).last().click();
  await expect(panels.last()).toContainText("Concurrent requests");
});

for (const [slug, brand, approval, keySetting] of [
  ["openai", "ChatGPT", "Open OpenAI", "Enable OpenAI-hosted video"],
  ["xai", "Grok", "Open xAI", "Concurrent requests"],
]) {
  test(`${brand} readers can follow device sign-in through renewal`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`./providers/${slug}/`);
    const oauth = page.getByRole("tab", { name: `${brand} (OAuth)` });
    await oauth.first().click();
    await expect(oauth.last()).toHaveAttribute("aria-selected", "true");
    const panels = page.getByRole("tabpanel");
    await expect(panels.first()).toContainText(approval);
    await expect(panels.last()).toContainText(`Continue with ${brand}`);
    for (const name of [`${brand} device code`, `Edit a ${brand} subscription`]) {
      const image = panels.getByRole("img", { name });
      await image.scrollIntoViewIfNeeded();
      await expect.poll(() => image.evaluate((img) => img.naturalWidth)).toBeGreaterThan(0);
    }
    await page.getByRole("tab", { name: "API key" }).last().click();
    await expect(panels.last()).toContainText(keySetting);
  });
}

test("OpenRouter readers can find the manual OAuth code and key renewal steps", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("./providers/openrouter/");
  const oauth = page.getByRole("tab", { name: "OAuth", exact: true });
  await oauth.first().click();
  await expect(oauth.last()).toHaveAttribute("aria-selected", "true");
  const panels = page.getByRole("tabpanel");
  await expect(panels.first()).toContainText("Connect account");
  await expect(panels.last()).toContainText("Continue with OpenRouter");
  for (const name of [/OpenRouter authorization code/, /Edit an OpenRouter OAuth account/]) {
    const image = panels.getByRole("img", { name });
    await image.scrollIntoViewIfNeeded();
    await expect.poll(() => image.evaluate((img) => img.naturalWidth)).toBeGreaterThan(0);
  }
  await page.getByRole("tab", { name: "API key" }).last().click();
  await expect(panels.last()).toContainText("Concurrent requests");
});

test("TypeSafe readers can find Jev decisions and Intent routing from the overview", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("./providers/");
  const article = page.getByRole("article");
  await article.getByRole("link", { name: "TypeSafe", exact: true }).click();
  await expect(article.getByRole("heading", { level: 1 })).toHaveText("TypeSafe");
  await expect(article.getByRole("link", { name: "TypeSafe console" })).toHaveAttribute(
    "href", "https://console.typesafe.ai/keys",
  );
  await expect(article.getByRole("listitem").filter({ hasText: "Account name" }).first()).toBeVisible();
  await expect(article).not.toContainText("codex is reserved");
  await expect(article.locator(".alert--warning")).toContainText("Disconnect");
  await expect(article).toContainText("GET /v1/models?purpose=decision");
  await expect(article).toContainText("POST /v1/systemone");
  await expect(article.getByRole("link", { name: "Try the Playground" })).toHaveCount(0);
  for (const name of [/Test connection/i, /keep the saved key/i, /Task classification/i, /Circuit breaker/i]) {
    const image = article.getByRole("img", { name });
    await image.scrollIntoViewIfNeeded();
    await expect.poll(() => image.evaluate((img) => img.naturalWidth)).toBeGreaterThan(0);
  }
});

for (const width of [390, 1330]) {
  test(`Smart Routing groups its strategies under Routing at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("./");
    const mobile = width < 500;
    if (mobile) await page.getByRole("button", { name: "Toggle navigation bar" }).click();
    const menu = page.locator(mobile ? ".navbar-sidebar" : ".theme-doc-sidebar-menu");
    const group = menu.getByRole("button", { name: "Smart Routing", exact: true });
    const peer = menu.getByRole("link", { name: "Failover", exact: true });
    const strategy = menu.getByRole("link", { name: "Balanced", exact: true });
    await expect(group).toBeVisible();
    await expect(group).toHaveCSS("font-weight", await peer.evaluate(el => getComputedStyle(el).fontWeight));
    expect(await group.evaluate(el => getComputedStyle(el, "::before").maskImage)).not.toBe("none");
    if (await group.getAttribute("aria-expanded") === "true") await group.click();
    await expect(strategy).toBeHidden();
    await group.click();
    await expect(strategy).toBeVisible();
    await expect.poll(async () => (await strategy.boundingBox()).x).toBeGreaterThan((await group.boundingBox()).x);
    await strategy.click();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Balanced");
  });
}

test("Tag Manager initializes once across docs navigation", async ({ page }) => {
  const url = "https://www.googletagmanager.com/gtm.js?id=GTM-MK5W8C29";
  const requests = [];
  page.on("request", (request) => {
    if (request.url() === url) requests.push(request.url());
  });
  await page.goto("./");
  expect(requests).toEqual([url]);
  await expect(page.locator(`head script[async][src="${url}"]`)).toHaveCount(1);
  await page.getByRole("navigation", { name: "Main" })
    .getByRole("link", { name: "Providers", exact: true }).click();
  await expect(page).toHaveURL(/\/providers\/?$/);
  expect(requests).toEqual([url]);
  expect(await page.evaluate(() => window.dataLayer.map(
    ([event, time]) => [event, time instanceof Date],
  ))).toEqual([["js", true]]);
});

test("search opens a comparison and its benchmark evidence", async ({ page }) => {
  await page.goto("./");
  const search = page.getByLabel("Search", { exact: true });
  await search.click();
  await search.pressSequentially("bifrost");
  await page.getByRole("option").filter({ hasText: "AI Gateway vs Bifrost" }).first().click();
  const article = page.getByRole("article");
  await expect(article.getByRole("heading", { level: 1 })).toHaveText("AI Gateway vs Bifrost");
  await article.getByRole("link", { name: "Gateway benchmark", exact: true }).click();
  await expect(article.getByRole("heading", { level: 1 })).toHaveText("Gateway benchmark");
  await expect(article.getByRole("link", { name: "Raw timings" })).toBeVisible();
});

test("compare is reachable on a phone and at the desktop breakpoint", async ({ page }) => {
  await page.setViewportSize({ width: 997, height: 768 });
  await page.goto("./");
  const tab = page.getByRole("link", { name: "Compare", exact: true });
  await expect(tab).toBeInViewport({ ratio: 1 });
  await expect(page.getByRole("link", { name: "GitHub", exact: true }).first()).toBeInViewport({ ratio: 1 });
  await page.setViewportSize({ width: 320, height: 700 });
  await page.getByRole("button", { name: "Toggle navigation bar" }).click();
  const menu = page.locator(".navbar-sidebar");
  await menu.getByRole("button", { name: /Back to main menu/ }).click();
  await menu.getByRole("link", { name: "Compare", exact: true }).click();
  await page.getByRole("article").getByRole("link", { name: "LiteLLM", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("AI Gateway vs LiteLLM");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
});

test("a custom server leaves the brand and Compare visible", async ({ page }) => {
  await page.goto("./compare/");
  await page.getByRole("button", { name: /^Server:/ }).click();
  await page.getByLabel("Custom server URL").fill("https://inference.example.org:8443");
  await page.getByRole("button", { name: "Apply" }).click();
  await page.evaluate(() => document.fonts.ready);
  for (const width of [1121, 1300, 1366, 1440, 1500]) {
    await page.setViewportSize({ width, height: 800 });
    const title = page.locator(".navbar__title");
    expect(await title.evaluate((el) => el.scrollWidth <= el.clientWidth), String(width)).toBe(true);
    const compare = await page.getByRole("link", { name: "Compare", exact: true }).boundingBox();
    const server = await page.getByRole("button", { name: /^Server:/ }).boundingBox();
    expect(compare.x + compare.width).toBeLessThanOrEqual(server.x);
  }
});

test("each comparison pairs the products and links to a hands-on check", async ({ page }) => {
  await page.goto("./compare/");
  const links = page.locator("article table a");
  const guides = await links.evaluateAll((items) =>
    items.map((link) => ({ name: link.innerText, url: link.href })),
  );
  expect(guides).toHaveLength(9);
  await page.setViewportSize({ width: 360, height: 780 });
  for (const { name, url } of guides) {
    await page.goto(url);
    const article = page.getByRole("article");
    const comparison = article.getByRole("table").first();
    await expect(comparison.getByRole("columnheader", { name: "AI Gateway" })).toBeVisible();
    await expect(comparison.getByRole("columnheader", { name, exact: true })).toBeVisible();
    await expect(article.getByRole("link", { name: "Quick Start", exact: true })).toBeVisible();
    await expect(article.getByRole("link", { name: "Gateway benchmark", exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth), name).toBe(360);
  }
});

test("Documentation opens the benchmark results and reproduction guide", async ({ page }) => {
  await page.goto("./");
  const sidebar = page.getByRole("navigation", { name: /Docs sidebar/i });
  await sidebar.getByRole("link", { name: "Gateway benchmark", exact: true }).click({timeout: 5000});
  await expect(page).toHaveURL(/\/benchmarks\/$/);
  const article = page.getByRole("article");
  await expect(article.getByRole("cell", { name: "137.45" })).toBeVisible();
  await article.getByRole("link", { name: "Reproduce the benchmark", exact: true }).click();
  await expect(article).toContainText("PROFILE_REQUESTS=200");
  await expect(article).toContainText("scripts/test-postgres.sh --profile-responses");
});
