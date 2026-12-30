const { test, expect } = require("./coverage.cjs");

for (const width of [390, 1440]) {
  test(`Quick Start enlarges a screenshot and returns to the same place at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 840 });
    await page.goto("./");
    const image = page
      .getByRole("article")
      .getByRole("img", { name: /organization name/i });
    await image.scrollIntoViewIfNeeded();
    await image.evaluate((img) => img.decode());
    const before = await image.boundingBox();
    const src = await image.getAttribute("src");
    await image.click();
    const modal = page.getByRole("dialog");
    await expect(modal).toBeVisible();
    const enlarged = modal.getByRole("img");
    await expect(enlarged).toHaveAttribute("src", src);
    expect((await enlarged.boundingBox()).width).toBeGreaterThan(
      before.width * 1.4,
    );
    await enlarged.click();
    await expect(modal).toBeHidden();
    await expect(
      page.getByRole("button", { name: /enlarge.*organization name/i }),
    ).toBeFocused();
    expect((await image.boundingBox()).y).toBeCloseTo(before.y, 0);
  });
}

test("provider screenshots open from the keyboard and close with Escape or the backdrop", async ({
  page,
}) => {
  await page.goto("./providers/anthropic/");
  const trigger = page.getByRole("button", {
    name: /enlarge.*anthropic account details/i,
  });
  await trigger.press("Enter");
  const modal = page.getByRole("dialog");
  await expect(modal).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(trigger).toBeFocused();
  await trigger.press("Space");
  await expect(modal).toBeVisible();
  await page.mouse.click(5, 5);
  await expect(modal).toBeHidden();
  await trigger.click();
  await modal.getByRole("button", { name: "Close", exact: true }).click();
  await expect(trigger).toBeFocused();
});
