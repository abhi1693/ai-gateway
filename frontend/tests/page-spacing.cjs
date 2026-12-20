const assert = require("node:assert/strict");

// Check the rendered edges, including margins outside the content wrapper
// and margins that collapse through the last panel.
module.exports = async function checkPageSpacing(page, name) {
  const { top, left, right, bottom } = await page
    .locator("#content")
    .evaluate((main) => {
      const frame = main.getBoundingClientRect();
      const content = main.querySelector(".content");
      const header = content
        .querySelector(".page-header, .pg-top")
        .getBoundingClientRect();
      const blocks = [...content.children].filter(
        (el) => el.offsetHeight && !el.matches("dialog"),
      );
      return {
        top: blocks[0].getBoundingClientRect().top - frame.top,
        left: header.left - frame.left,
        right: frame.right - header.right,
        bottom:
          content.getBoundingClientRect().bottom -
          blocks.at(-1).getBoundingClientRect().bottom,
      };
    });
  assert(
    top >= 16 &&
      top <= 24 &&
      [left, right, bottom].every((edge) => Math.abs(edge - top) < 1),
    name + " page spacing " + JSON.stringify({ top, left, right, bottom }),
  );
};
