// Exercise the same searchable picker that keyboard and pointer users see.
async function choose(input, option) {
  await input.click();
  const list = input.page().getByRole("listbox");
  const item =
    typeof option === "object"
      ? list.getByRole("option", { name: option.label, exact: true })
      : list.locator(
          '[role="option"][data-value=' + JSON.stringify(option) + "]",
        );
  await item.click();
  await list.waitFor({ state: "hidden" });
}

module.exports = { choose };
