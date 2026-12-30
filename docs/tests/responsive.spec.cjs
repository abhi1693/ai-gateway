const { test, expect } = require("./coverage.cjs");

test("tablet search leaves the server picker usable", async ({ page }) => {
  await page.goto("./");
  const trigger = page.getByRole("button", { name: /^Server:/ });
  const search = page.getByLabel("Search", { exact: true });
  for (const width of [577, 768, 996]) {
    await page.setViewportSize({ width, height: 640 });
    await search.focus();
    await expect(trigger).toBeInViewport({ ratio: 1 });
    const box = await trigger.boundingBox();
    expect(box.x + box.width).toBeLessThanOrEqual(
      (await search.boundingBox()).x,
    );
    await trigger.click();
    await expect(page.getByLabel("Custom server URL")).toBeInViewport({
      ratio: 1,
    });
    await page.keyboard.press("Escape");
  }
});

test("phone troubleshooting tables leave room for instructions", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto("./batch-processing/troubleshooting/");
  const row = page
    .getByRole("row")
    .filter({ hasText: "invalid_batch_request" });
  const cells = row.getByRole("cell");
  await expect(cells).toHaveCount(2);
  const description = await cells.last().boundingBox();
  expect(description.width).toBeGreaterThan(160);
  expect(description.x + description.width).toBeLessThanOrEqual(320);
});

test("audio request fields fit narrow phones and remain reachable in landscape", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto("./api-reference/audio/transcribe-audio/");
  await page.getByRole("button", { name: "Try it" }).click();
  const dialog = page.getByRole("dialog");
  const form = await dialog.boundingBox();
  const token = await dialog
    .getByPlaceholder("Paste your workspace token")
    .boundingBox();
  expect(token.x + token.width).toBeLessThanOrEqual(form.x + form.width - 10);
  await page.setViewportSize({ width: 667, height: 320 });
  await expect(
    dialog.getByRole("button", { name: "Send request" }),
  ).toBeInViewport({ ratio: 1 });
  await dialog.locator('input[type="file"]').scrollIntoViewIfNeeded();
  await expect(dialog.locator('input[type="file"]')).toBeInViewport({
    ratio: 1,
  });
});

test("request and response examples stay in view on short laptops", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1150, height: 600 });
  await page.goto("./api-reference/chat/create-chat-completion/");
  await page.evaluate(() => window.scrollTo({ top: 500, behavior: "instant" }));
  await expect(page.locator(".api-request pre")).toBeInViewport({ ratio: 1 });
  await expect(page.locator(".response-example pre")).toBeInViewport({
    ratio: 1,
  });
});
