const assert = require("node:assert/strict");
const { choose } = require("./combobox.cjs");

module.exports = async function checkAliasEditor(page, { snap, width }) {
  const editor = page.locator("form.alias-policy");
  const tab = (name) => editor.getByRole("button", { name, exact: true });
  const select = (name) => editor.getByRole("combobox", { name, exact: true });
  const save = tab("Save alias");
  const count = (name) => tab(name).locator(".segment-count").innerText();

  assert.equal(await editor.locator("details,summary").count(), 0);
  assert.equal(
    await editor
      .locator("[data-section=routing] button")
      .filter({
        hasText: /Web search|task rule|limits/i,
      })
      .count(),
    0,
  );
  assert.equal(await count("Responses"), "1");
  assert.equal(await editor.locator(".segment-count").count(), 1);
  assert(
    await save.evaluate(
      (el) => el.getBoundingClientRect().bottom <= innerHeight,
    ),
  );
  await tab("Responses").focus();
  await page.keyboard.press("Enter");
  assert.equal(await select("Web search").getAttribute("data-value"), "deny");
  await choose(select("Web search"), "allow");
  assert.equal(await select("Search provider").count(), 0);
  await choose(select("Web search"), "deny");
  await choose(select("Structured output"), "require");
  await choose(select("Maximum answer attempts"), "2");
  assert.equal(await count("Responses"), "3");
  await snap("alias-responses", editor.getByLabel("Invalid JSON"));

  await tab("Limits").click();
  await editor.getByLabel("Web searches", { exact: true }).fill("0");
  const calls = editor.locator("[name=max_calls]");
  await calls.fill("8");
  await tab("Routing").click();
  await save.click();
  await editor.locator("#max_calls:focus").waitFor();
  await calls.fill("3");
  assert.equal(await count("Limits"), "2");
  await snap("alias-limits", calls);

  await tab("Task rules").click();
  await tab("Add task rule").click();
  await tab("Routing").click();
  await save.click();
  await editor.locator("#task-0:focus").waitFor();
  await snap("alias-incomplete-rule", editor.getByRole("alert"));
  await editor.getByLabel("Exact task ID or routing task").fill("draft");
  await save.click();
  await editor.locator("#order-0:focus").waitFor();
  await choose(select("Add model in priority order"), "gpt-5.4");
  await tab("Routing").click();
  assert.equal(await count("Task rules"), "1");
  await snap("alias-configured", save);
  const rows = await editor
    .locator(".section-tabs button")
    .evaluateAll(
      (buttons) => new Set(buttons.map((item) => item.offsetTop)).size,
    );
  assert.equal(rows, 1, "alias tabs with counts must fit at " + width);
  await tab("Responses").click();
  assert.equal(
    await select("Maximum answer attempts").getAttribute("data-value"),
    "2",
  );
  await tab("Add schema").click();
  await editor.getByLabel("Output schema").fill("{");
  await tab("Limits").click();
  await save.click();
  await editor.locator("#output-schema:focus").waitFor();
  await tab("Remove schema").click();
  assert.equal(await count("Responses"), "3");
};
