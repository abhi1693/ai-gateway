const { componentTest, expect } = require("./component.cjs");
const test = componentTest("thread-fixture.tsx");

test("the thread preserves repeated filenames, text alternatives and safe links", async ({
  page,
}) => {
  await expect(page.getByText("same.pdf", { exact: true })).toHaveCount(2);
  await expect(page.getByText("image", { exact: true })).toHaveCount(2);
  await expect(page.getByText("file.pdf", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Help" })).toHaveAttribute(
    "rel",
    "noopener noreferrer nofollow",
  );
  await expect(page.getByText("Offsite", { exact: true })).toBeVisible();
  await expect(page.getByRole("img", { name: "Offsite" })).toHaveCount(0);
});

test("the runtime submits one draft and cancels an in-progress reply", async ({
  page,
}) => {
  const prompt = page.getByRole("textbox", { name: "Prompt" });
  await prompt.fill("hello");
  await page.getByRole("button", { name: "Submit draft" }).click();
  await expect(page.getByText("Generating", { exact: true })).toBeVisible();
  await expect(prompt).toBeDisabled();
  await page.getByRole("button", { name: "Cancel reply" }).click();
  await expect(prompt).toBeEnabled();
  await expect(page.getByText("Submissions 1")).toBeVisible();
  await expect(prompt).toHaveValue("hello");
});
