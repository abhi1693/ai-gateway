const { componentTest, expect } = require("./component.cjs");

const test = componentTest("workspace-controls-fixture.tsx");
const button = (page, name) => page.getByRole("button", { name, exact: true });

test("clipboard confirmation requires a successful write", async ({ page }) => {
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await button(page, "Copy Model ID").click();
  await expect(page.getByText("Copied.", { exact: true })).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    "test/model",
  );
  await button(page, "Copy JSON").click();
  await expect
    .poll(() => page.evaluate(() => navigator.clipboard.readText()))
    .toBe('{"value":"fixture"}');
});

test("without clipboard access the exact visible value stays selected", async ({
  page,
}) => {
  await page.evaluate(() =>
    Object.defineProperty(navigator, "clipboard", { value: undefined }),
  );
  await button(page, "Copy Model ID").click();
  await expect(page.getByText(/Copy was blocked/)).toBeVisible();
  expect(await page.evaluate(() => getSelection().toString())).toBe(
    "test/model",
  );
  await expect(page.getByText("Copied.", { exact: true })).toHaveCount(0);
  for (const [index, label, expected] of [
    [0, "Token", "synthetic"],
    [1, "Payload", "first\nsecond"],
  ]) {
    await button(page, "Copy").nth(index).click();
    const field = page.getByRole("textbox", { name: label });
    await expect(field).toBeFocused();
    expect(
      await field.evaluate((el) =>
        el.value.slice(el.selectionStart, el.selectionEnd),
      ),
    ).toBe(expected);
  }
});

test("a rejected message write offers manual copy and returns focus on Escape", async ({
  page,
}) => {
  await page.evaluate(() =>
    Object.defineProperty(navigator, "clipboard", {
      value: {
        writeText: () =>
          Promise.reject(new DOMException("Denied", "NotAllowedError")),
      },
    }),
  );
  const copy = button(page, "Copy message");
  await copy.click();
  const field = page.getByRole("textbox", { name: "Text to copy" });
  await expect(field).toBeVisible();
  await expect(field).toBeFocused();
  await expect(field).toHaveValue("A reply");
  expect(
    await field.evaluate((el) =>
      el.value.slice(el.selectionStart, el.selectionEnd),
    ),
  ).toBe("A reply");
  await field.press("Escape");
  await expect(field).toBeHidden();
  await expect(copy).toBeFocused();
});

test("workspace keyboard navigation wraps and returns to its trigger", async ({
  page,
}) => {
  const trigger = button(page, "Switch workspace");
  await trigger.press("Enter");
  const search = page.getByLabel("Find workspace");
  await expect(search).toBeFocused();
  await search.press("ArrowUp");
  const last = page.getByRole("link", { name: "New workspace" });
  await expect(last).toBeFocused();
  await last.press("ArrowDown");
  const first = page
    .locator(".scope-menu")
    .getByRole("link", { name: /Research/ });
  await expect(first).toBeFocused();
  await expect(first).toHaveAttribute("aria-current", "true");
  await first.press("ArrowDown");
  await expect(page.getByRole("link", { name: "Analysis" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(trigger).toBeFocused();
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await trigger.click();
  await search.fill("missing");
  await expect(page.getByText("No matching workspace")).toBeVisible();
  await search.fill(" ANA ");
  await expect(first).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Analysis" })).toBeVisible();
  await page.getByText("test/model", { exact: true }).click();
  await expect(trigger).toHaveAttribute("aria-expanded", "false");
  await trigger.click();
  await expect(search).toHaveValue("");
});

test("a saved confirmation follows the navigation once", async ({ page }) => {
  const saved = page.getByText("Workspace saved.");
  await button(page, "Save workspace").click();
  await expect(page).toHaveURL(/#saved$/);
  await expect(saved).toHaveCount(0);
  await page.reload();
  await expect(saved).toBeVisible();
  await page.reload();
  await expect(button(page, "Save workspace")).toBeVisible();
  await expect(saved).toHaveCount(0);
});

test("corrupt, expired and wrong-page confirmations never reappear", async ({
  page,
}) => {
  for (const raw of [
    "not JSON",
    JSON.stringify({ path: "/", expires: 0, message: "Stale" }),
    JSON.stringify({
      path: "/other",
      expires: Date.now() + 60000,
      message: "Stale",
    }),
    JSON.stringify({ path: "/", expires: Date.now() + 60000, message: 1 }),
  ]) {
    await page.evaluate(
      (value) => sessionStorage.setItem("gateway:confirmation", value),
      raw,
    );
    await page.reload();
    await expect(button(page, "Save workspace")).toBeVisible();
    await expect
      .poll(() =>
        page.evaluate(() => sessionStorage.getItem("gateway:confirmation")),
      )
      .toBeNull();
    await expect(page.getByText(/^(Stale|1)$/)).toHaveCount(0);
  }
});

test("blocked storage still confirms the successful action on this page", async ({
  page,
}) => {
  await page.evaluate(() =>
    Object.defineProperty(window, "sessionStorage", {
      get() {
        throw new DOMException("Storage blocked", "SecurityError");
      },
    }),
  );
  await button(page, "Save workspace").click();
  await expect(page.getByText("Workspace saved.")).toBeVisible();
});
