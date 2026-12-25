const path = require("node:path");
const { build } = require("esbuild");
const { expect, test } = require("@playwright/test");

let script;
test.beforeAll(async () => {
  const result = await build({
    entryPoints: [path.join(__dirname, "table-fixture.tsx")],
    bundle: true,
    write: false,
    jsx: "automatic",
    define: { "process.env.NODE_ENV": '"production"' },
  });
  script = result.outputFiles[0].text;
});

async function open(page, label) {
  await page.setContent('<div id="root"></div>');
  await page.addScriptTag({ content: script });
  const region = page.getByRole("region", { name: label, exact: true });
  const names = () => region.locator("tbody td:first-child").allTextContents();
  return { region, names };
}

test("sorts text naturally and numbers by value", async ({ page }) => {
  const { region, names } = await open(page, "few");
  const model = region.getByRole("columnheader", { name: "Model" });
  await model.getByRole("button").click();
  await expect(model).toHaveAttribute("aria-sort", "ascending");
  expect(await names()).toEqual(["model-1", "Model-2", "model-10"]);
  await model.getByRole("button").click();
  await expect(model).toHaveAttribute("aria-sort", "descending");
  expect(await names()).toEqual(["model-10", "Model-2", "model-1"]);
  await model.getByRole("button").click();
  await expect(model).not.toHaveAttribute("aria-sort");
  expect(await names()).toEqual(["model-10", "Model-2", "model-1"]);

  const requests = region.getByRole("columnheader", { name: "Requests" });
  await requests.getByRole("button").click();
  await expect(requests).toHaveAttribute("aria-sort", "descending");
  expect(await names()).toEqual(["Model-2", "model-1", "model-10"]);
  await expect(
    region.getByRole("columnheader", { name: "Actions" }).getByRole("button"),
  ).toHaveCount(0);
});

test("searches every page and returns to the first", async ({ page }) => {
  const { region, names } = await open(page, "many");
  const next = region.getByRole("button", { name: "Next page" });
  await next.click();
  await next.click();
  await expect(region.getByText("21–23 of 23")).toBeVisible();
  await expect(next).toBeDisabled();
  const search = region.getByRole("searchbox", { name: "Search many" });
  await search.fill("MODEL-2");
  await expect(region.getByText("1–5 of 5")).toBeVisible();
  expect(await names()).toEqual([
    "model-2",
    "model-20",
    "model-21",
    "model-22",
    "model-23",
  ]);
  // Rendered-only columns are not searchable.
  await search.fill("Open");
  await expect(region.getByText("No matching results.")).toBeVisible();
});

test("keeps the page on refresh and clamps it when rows shrink", async ({
  page,
}) => {
  const { region } = await open(page, "many");
  const next = region.getByRole("button", { name: "Next page" });
  await next.click();
  await next.click();
  await page.getByRole("button", { name: "Refresh rows" }).click();
  await expect(region.getByText("21–23 of 23")).toBeVisible();
  await page.getByRole("button", { name: "Shrink rows" }).click();
  await expect(region.getByText("11–12 of 12")).toBeVisible();
});

test("leaves server-paged rows in source order", async ({ page }) => {
  const { region } = await open(page, "paged");
  await expect(region.locator("tbody tr")).toHaveCount(23);
  await expect(region.getByText("Server pager")).toBeVisible();
  await expect(region.getByRole("searchbox")).toHaveCount(0);
  await expect(region.locator("thead button")).toHaveCount(0);
});
