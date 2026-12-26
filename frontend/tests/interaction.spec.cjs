const { componentTest, expect } = require("./component.cjs");

const test = componentTest("interaction-fixture.tsx");
const search = (page) =>
  page.getByRole("searchbox", { name: "Search options" });
const city = (page) => page.getByRole("combobox", { name: "City" });

test("choosing a city skips disabled options and wraps from either end", async ({
  page,
}) => {
  const field = city(page);
  const box = search(page);
  await expect(field).toHaveAttribute("aria-expanded", "false");
  expect(await field.evaluate((input) => input.checkValidity())).toBe(false);
  await field.press("ArrowUp");
  await expect(box).toBeFocused();
  await expect(page.getByRole("option", { name: "Pick a city" })).toHaveCount(
    0,
  );
  await box.press("Enter");
  await expect(field).toHaveValue("Paris");
  expect(await field.evaluate((input) => input.checkValidity())).toBe(true);
  await field.press("Enter");
  await box.press("Home");
  await box.press("ArrowDown");
  await box.press("Enter");
  await expect(field).toHaveValue("Paris");
  await field.press("ArrowDown");
  await box.press("End");
  await box.press("ArrowUp");
  await box.press("Enter");
  await expect(field).toHaveValue("New York");
  await field.press("Enter");
  await box.press("Tab");
  await expect(page.getByRole("button", { name: "Toggle lock" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(field).toBeDisabled();
});

test("typing filters by accent, group and label without committing an invalid choice", async ({
  page,
}) => {
  const field = city(page);
  await field.fill("Montreal");
  const box = search(page);
  await expect(box).toHaveValue("Montreal");
  const disabled = page.getByRole("option", { name: "Montréal" });
  await expect(disabled).toBeDisabled();
  await disabled.hover();
  await expect(disabled).not.toHaveAttribute("aria-selected", "true");
  await box.press("Enter");
  await expect(field).toHaveValue("Pick a city");
  await box.fill("missing");
  await expect(page.getByRole("option", { name: "No matches" })).toBeVisible();
  await box.press("ArrowUp");
  await box.press("Enter");
  await expect(box).toBeFocused();
  await box.fill("Europe PAR");
  await box.press("Home");
  expect(await box.evaluate((input) => input.selectionStart)).toBe(0);
  await box.press("Escape");
  await expect(field).toBeFocused();
  await expect(field).toHaveValue("Pick a city");
  await field.press("Escape");
  await field.click();
  await box.click();
  await page.getByRole("option", { name: "Paris" }).click();
  await expect(field).toHaveValue("Paris");
});

test("a popover above a low field stays inside the viewport and closes on outside clicks", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 520 });
  await page.addStyleTag({
    content:
      ".ui-select { display:block; margin-top:380px } .combo-popup { margin:0; position:fixed }",
  });
  const field = city(page);
  await field.click();
  await expect(search(page)).toBeFocused();
  const anchor = await field.boundingBox();
  const option = await page
    .getByRole("option", { name: "Paris" })
    .boundingBox();
  expect(option.y + option.height).toBeLessThan(anchor.y);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.mouse.wheel(0, 30);
  await page.getByRole("heading", { name: "Activity" }).click();
  await expect(field).toHaveAttribute("aria-expanded", "false");
});

test("counted and cursor pagination expose different limits", async ({
  page,
}) => {
  const counted = page.getByRole("region", { name: "Counted" });
  const cursor = page.getByRole("region", { name: "Cursor" });
  await expect(counted.getByText("0 results")).toBeVisible();
  await expect(
    counted.getByRole("button", { name: "Next page" }),
  ).toBeDisabled();
  await counted.getByRole("combobox").click();
  await counted.getByRole("option", { name: "25 per page" }).click();
  await expect(counted.getByRole("combobox")).toHaveValue("25 per page");
  const next = cursor.getByRole("button", { name: "Next page" });
  const previous = cursor.getByRole("button", { name: "Previous page" });
  await expect(previous).toBeDisabled();
  await next.click();
  await expect(cursor.getByText("Page 2")).toBeVisible();
  await expect(next).toBeDisabled();
  await previous.click();
  await expect(cursor.getByText("Page 1")).toBeVisible();
});

test("failed confirmation keeps the dialog open for retry and hides exception details", async ({
  page,
}) => {
  await page.getByRole("button", { name: "Return to history" }).click();
  await expect(page.getByRole("heading", { name: "History" })).toBeVisible();
  const toggle = page.getByRole("button", { name: "Retry request?" });
  await toggle.click();
  const dialog = page.getByRole("dialog");
  const retry = dialog.getByRole("button", { name: "Retry" });
  await retry.click();
  await expect(
    dialog.getByText("The request failed. Please try again."),
  ).toBeVisible();
  await expect(page.getByText(/hidden diagnosis/)).toHaveCount(0);
  await retry.click();
  await expect(dialog.getByText("Not yet available.")).toBeVisible();
  await retry.click();
  await expect(dialog).toHaveCount(0);
  await expect(toggle).toBeFocused();
});

test("usage intervals distinguish missing usage from zero during keyboard and touch navigation", async ({
  page,
}) => {
  await page.addStyleTag({
    content:
      ".plot-area {position:relative;display:flex;width:160px;height:100px}.chart-interval {flex:1}.chart-tooltip{position:absolute;width:140px;height:70px;pointer-events:none} .chart-guide {position:absolute} body {height:2200px}",
  });
  const plot = page.getByRole("figure", { name: "Usage" });
  const bars = plot.getByRole("button");
  await expect(bars.first()).toHaveAccessibleName(/First.*Tokens 0/);
  await bars.first().focus();
  await bars.first().press("ArrowLeft");
  await expect(bars.first()).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(bars.nth(1)).toBeFocused();
  await expect(bars.nth(1)).toHaveAccessibleName(/Second.*Tokens unavailable/);
  await expect(plot.getByText("—")).toBeVisible();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  await expect(bars.last()).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(plot.getByText("Third")).toHaveCount(0);
  await bars.last().click();
  await expect(plot.getByText("Third")).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, 2000));
  await expect(plot.getByText("Third")).toBeHidden();
  await bars.first().scrollIntoViewIfNeeded();
  await bars.first().dispatchEvent("pointerover", { pointerType: "touch" });
  await expect(plot.getByText("Third")).toBeVisible();
  await bars.first().hover();
  await expect(plot.getByText("First")).toBeVisible();
  await page.mouse.move(0, 0);
  await expect(plot.getByText("First")).toHaveCount(0);
});
