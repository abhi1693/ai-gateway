const { test, expect } = require("@playwright/test");
const defaultOrigin = new URL(process.env.DOCS_GATEWAY_URL).origin;
const defaultLabel =
  defaultOrigin === "http://localhost:4501" ? "Local" : "Hosted";

test("server choice updates links, callbacks and copied commands across pages", async ({
  page,
  context,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("./api-reference/");
  const server = page.getByRole("button", { name: /^Server:/ });
  await expect(server).toHaveAccessibleName("Server: " + defaultLabel);
  const article = page.getByRole("article");
  await expect(article).toContainText(defaultOrigin + "/v1");
  const origin = "https://custom.example.org:8443";
  await server.click();
  await page.getByLabel("Custom server URL").fill(origin + "/v1/");
  await page.getByRole("button", { name: "Apply" }).click();
  await expect(article).toContainText(origin + "/v1");
  await expect(article).not.toContainText("/v1/v1");
  await article.getByRole("link", { name: "Send an API request" }).click();
  const setup = article.locator("pre").first();
  await expect(setup).toContainText("export GATEWAY_URL=" + origin);
  await setup.hover();
  await article
    .getByRole("button", { name: /copy code/i })
    .first()
    .click();
  await expect
    .poll(() => page.evaluate(() => navigator.clipboard.readText()))
    .toContain(origin);
  await page.goto("./providers/gemini/");
  await expect(article).toContainText(
    origin + "/auth/providers/gemini/callback",
  );
  await expect(article).toContainText(
    "https://generativelanguage.googleapis.com/v1beta/openai",
  );
  await page.goto("./");
  await expect(
    article.getByRole("link", { name: "AI Gateway" }),
  ).toHaveAttribute("href", origin + "/");
  await server.click();
  await page
    .getByRole("button", { name: new RegExp("^" + defaultLabel) })
    .click();
  await page.reload();
  await expect(server).toHaveAccessibleName("Server: " + defaultLabel);
  await expect(article).not.toContainText(origin);
});

test("mobile server dropdown rejects unsafe URLs and supports local Docker", async ({
  page,
}) => {
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto("./api-reference/");
  const server = page.getByRole("button", { name: /^Server:/ });
  await server.click();
  const input = page.getByLabel("Custom server URL");
  await expect(input).toBeInViewport({ ratio: 1 });
  for (const url of [
    "javascript:alert(1)",
    "https://user:secret@example.com",
    "https://example.org/?token=x",
    "https://example.org/$(id)",
  ]) {
    await input.fill(url);
    await input.press("Enter");
    await expect(page.getByRole("alert")).toBeVisible();
  }
  await page.keyboard.press("Escape");
  await expect(input).toBeHidden();
  await server.click();
  await page.getByRole("button", { name: /^Local/ }).click();
  await expect(page.getByRole("article")).toContainText(
    "http://localhost:4501/v1",
  );
});
