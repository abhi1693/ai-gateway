const { test, expect } = require("./coverage.cjs");

test("the overview covers inference and the sidebar links to every exported operation", async ({
  page,
}) => {
  await page.goto("./api-reference/");
  const article = page.getByRole("article");
  await expect(article).toContainText("GET /v1/models");
  await expect(article).not.toContainText(/dashboard and authentication/i);
  await expect(article).toContainText("Bearer <gateway-token>");
  const spec = require("../static/inference.openapi.json");
  expect(Object.keys(spec.paths)).toContain("/v1/chat/completions");
  expect(Object.keys(spec.paths).every((path) => path.startsWith("/v1/"))).toBe(
    true,
  );
  expect(spec.security).toEqual([{ gatewayToken: [] }]);
  const sidebar = page.getByRole("complementary");
  const categories = sidebar.locator(".theme-doc-sidebar-item-category");
  const urls = new Set();
  for (const category of await categories.all()) {
    const toggle = category.getByRole("button");
    await toggle.click();
    const links = category.getByRole("link");
    await expect(links.first()).toBeVisible();
    for (const url of await links.evaluateAll((items) =>
      items.map((a) => a.href),
    ))
      urls.add(url);
    await toggle.click();
  }
  expect(urls.size).toBe(
    Object.values(spec.paths).flatMap(Object.values).length,
  );
});

test("the downloadable contract and endpoint index contain only token operations", async ({
  page,
  request,
}) => {
  await page.goto("./api-reference/");
  const article = page.getByRole("article");
  const href = await article
    .getByRole("link", { name: "Download OpenAPI schema" })
    .getAttribute("href");
  const schema = await (await request.get(href)).json();
  expect(schema).toEqual(require("../static/inference.openapi.json"));
  const links = await article
    .getByRole("link")
    .evaluateAll((nodes) => nodes.map((a) => a.textContent));
  for (const operations of Object.values(schema.paths)) {
    for (const op of Object.values(operations))
      expect(links).toContain(op.summary);
  }
  expect(
    (await request.get("./api-reference/account/get-account/")).status(),
  ).toBe(404);
});

test("model discovery uses a gateway token and explains purpose", async ({
  page,
}) => {
  await page.goto("./api-reference/");
  const sidebar = page.getByRole("complementary");
  await sidebar.getByRole("button", { name: "Models", exact: true }).click();
  await sidebar.getByText("List models", { exact: true }).click();
  const article = page.getByRole("article");
  await expect(article).toContainText("purpose");
  await expect(article).toContainText("embedding");
  await expect(article).not.toContainText(/Cookie|X-CSRF-Token|X-Workspace-ID/);
  await expect(article.locator("pre").first()).toContainText(
    "Authorization: Bearer <gateway-token>",
  );
});

test("binary and streaming operations describe the wire format", async ({
  page,
}) => {
  const article = page.getByRole("article");
  await page.goto("./api-reference/jobs/watch-job-events/");
  await expect(article).toContainText("text/event-stream");
  await page.goto("./api-reference/videos/download-video/");
  await expect(article).toContainText("video/mp4");
  await expect(article.locator("pre").first()).toContainText(
    "/v1/videos/<video_id>/content",
  );
});

test("batch inputs cover inline and file submission", async ({ page }) => {
  await page.goto("./api-reference/batches/create-batch/");
  const article = page.getByRole("article");
  await expect(article).toContainText("input_file_id");
  await expect(article).toContainText("custom_id");
  await expect(article).toContainText("Idempotency-Key");
});

test("search opens a generated operation from another section", async ({
  page,
}) => {
  await page.goto("./providers/");
  const input = page.getByLabel("Search", { exact: true });
  await input.click();
  await input.pressSequentially("Transcribe audio");
  await page
    .getByRole("option")
    .filter({ hasText: /Transcribe\s+audio/i })
    .first()
    .click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "Transcribe audio",
  );
});

const clients = {
  cURL: "curl --request",
  Python: "requests.request",
  TypeScript: "fetch(",
  PHP: "curl_init(",
  Go: "http.NewRequest(",
  Java: "HttpRequest.newBuilder(",
  Ruby: "Net::HTTP",
};

test("request languages follow the server and persist across operations", async ({
  page,
}) => {
  await page.goto("./api-reference/chat/create-chat-completion/");
  const picker = page.getByRole("button", { name: /^Request language:/ });
  await expect(picker).toHaveText("cURL");
  await page.getByRole("button", { name: /^Server:/ }).click();
  await page
    .getByLabel("Custom server URL")
    .fill("https://custom.example.org:9443");
  await page.getByRole("button", { name: "Apply" }).click();
  const request = page.getByRole("article").locator("pre").first();
  for (const [language, client] of Object.entries(clients)) {
    await picker.click();
    await page
      .getByRole("menuitemradio", { name: language, exact: true })
      .click();
    for (const value of [
      client,
      "https://custom.example.org:9443/v1/chat/completions",
      language === "Ruby" ? "Net::HTTP::Post" : "POST",
      "Authorization",
      "Bearer <gateway-token>",
      "application/json",
      "messages",
    ]) {
      await expect(request).toContainText(value);
    }
  }
  await page.goto("./api-reference/models/list-models/");
  await expect(picker).toHaveText("Ruby");
  await expect(request).toContainText("Net::HTTP");
  await expect(request).not.toContainText("X-CSRF-Token");
});

test("mobile upload examples include the file and token fields in each language", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await page.goto("./api-reference/audio/transcribe-audio/");
  const picker = page.getByRole("button", { name: /^Request language:/ });
  const request = page.getByRole("article").locator("pre").first();
  for (const language of Object.keys(clients)) {
    await picker.click();
    await page
      .getByRole("menuitemradio", { name: language, exact: true })
      .click();
    for (const part of ["<file>", "<model>", "Bearer <gateway-token>"])
      await expect(request).toContainText(part);
    await expect(request).not.toContainText("application/json");
    expect(
      await page.evaluate(() => document.body.scrollWidth),
    ).toBeLessThanOrEqual(360);
  }
});

for (const width of [1440, 360]) {
  test(`response examples and field descriptions stay in sync at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 850 });
    await page.goto("./api-reference/models/list-models/");
    const details = page.getByRole("region", { name: "Response", exact: true });
    const sample = page.getByRole("region", { name: "Response example" });
    const picker = details.getByRole("button", { name: /^Response status:/ });
    await expect(picker).toHaveText("200");
    await expect(details).toContainText("application/json");
    await expect(sample.locator("pre")).toContainText('"is_alias"');
    await expect(
      sample.getByRole("button", { name: /copy code/i }),
    ).toBeVisible();
    await details.getByText("Show child attributes").first().click();
    await expect(details.getByText("is_alias", { exact: true })).toBeVisible();
    const rect = await details.boundingBox();
    const preview = await sample.boundingBox();
    if (width === 1440)
      expect(preview.x).toBeGreaterThanOrEqual(rect.x + rect.width);
    else expect(preview.y + preview.height).toBeLessThanOrEqual(rect.y);
    await sample.getByRole("button", { name: "401" }).click();
    await expect(picker).toHaveText("401");
    await expect(details).toContainText("Invalid or missing API token.");
    await expect(sample.locator("pre")).toContainText('"error"');
    await picker.click();
    await page.getByRole("menuitemradio", { name: "200" }).click();
    await expect(sample.getByRole("button", { name: "200" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await expect(sample.locator("pre")).toContainText('"data"');
    expect(
      await page.evaluate(() => document.body.scrollWidth),
    ).toBeLessThanOrEqual(width);
  });
}

test("language menu supports keyboard selection and cancellation", async ({
  page,
}) => {
  await page.goto("./api-reference/models/list-models/");
  const trigger = page.getByRole("button", { name: /^Request language:/ });
  await expect(trigger).toBeEnabled();
  await trigger.press("Enter");
  const menu = page.getByRole("menu", { name: "Request language" });
  await expect(
    menu.getByRole("menuitemradio", { checked: true }),
  ).toBeFocused();
  await menu.focus();
  await expect(menu).toBeFocused();
  await page.keyboard.press("Home");
  await expect(menu.getByText("cURL")).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(menu.getByText("Python")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(trigger).toBeFocused();
  await expect(trigger).toHaveText("cURL");
  await trigger.press("Enter");
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  await expect(trigger).toHaveText("Ruby");
  await expect(menu).toBeHidden();
  await expect(trigger).toBeFocused();
});
