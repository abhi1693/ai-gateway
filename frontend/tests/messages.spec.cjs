const { componentTest, expect } = require("./component.cjs");
const { choose } = require("./combobox.cjs");
const test = componentTest("messages-fixture.tsx");
const button = (page, name) => page.getByRole("button", { name, exact: true });
const field = (page, i) =>
  page.getByRole("textbox", { name: "Message " + i, exact: true });
const role = (page, i) =>
  page.getByRole("combobox", { name: "Role for message " + i, exact: true });
const next = async (page) =>
  JSON.parse(
    await page.getByRole("status", { name: "Next messages" }).textContent(),
  );

test("removing one repeated attachment preserves the other payload and its focus", async ({
  page,
}) => {
  const files = button(page, "Remove report.csv");
  await expect(role(page, 1)).toBeDisabled();
  await files.last().focus();
  await files.first().evaluate((element) => element.click());
  await expect(files).toHaveCount(1);
  await expect(files).toBeFocused();
  expect(await next(page)).toEqual([
    {
      role: "user",
      content: [
        { type: "text", text: "Compare" },
        { type: "file", file: { filename: "report.csv", file_data: "Qg==" } },
        { type: "image_url" },
      ],
    },
  ]);
  await files.press("Enter");
  await button(page, "Remove image_url").click();
  await expect(role(page, 1)).toBeEnabled();
  expect(await next(page)).toEqual([{ role: "user", content: "Compare" }]);
});

test("partial messages enter a follow-up only after editing and can be reordered", async ({
  page,
}) => {
  await expect(field(page, 1)).toBeFocused();
  expect(await next(page)).toHaveLength(1);
  await expect(page.getByText(/Partial reply/)).toBeVisible();
  await field(page, 2).fill("Recovered");
  await expect(page.getByText(/Partial reply/)).toHaveCount(0);
  await button(page, "Move message 2 up").click();
  expect((await next(page))[0]).toEqual({
    role: "assistant",
    content: "Recovered",
  });
  await choose(role(page, 1), "developer");
  await button(page, "Move message 1 down").click();
  expect((await next(page))[1]).toEqual({
    role: "developer",
    content: "Recovered",
  });
  await button(page, "Remove message 2").click();
  await expect(field(page, 2)).toHaveCount(0);
  await button(page, "Run").click();
  await expect(field(page, 1)).toBeDisabled();
  await expect(button(page, "Add message")).toBeDisabled();
  await expect(button(page, "Remove image_url")).toBeDisabled();
});

test("instruction messages prepend while user messages append and receive focus", async ({
  page,
}) => {
  const add = button(page, "Add message");
  await add.click();
  await expect(field(page, 1)).toBeFocused();
  await field(page, 1).fill("Review data");
  await choose(
    page.getByRole("combobox", { name: "New message role" }),
    "user",
  );
  await add.click();
  await expect(field(page, 4)).toBeFocused();
  expect(await next(page)).toHaveLength(2);
  await field(page, 4).fill("Summarize");
  const sent = await next(page);
  expect(sent.map((m) => m.role)).toEqual(["system", "user", "user"]);
  expect(sent[0].content).toBe("Review data");
  expect(sent.at(-1).content).toBe("Summarize");
});
