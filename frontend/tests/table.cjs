const assert = require("node:assert/strict");

// Use the same checks in account and workspace flows, including detail drawers.
module.exports = async function checkTables(page, screen) {
  const problems = await page.locator("table:visible").evaluateAll((tables) => {
    function checkRows(table, label) {
      const scroll = table.parentElement;
      if (scroll.scrollWidth > scroll.clientWidth + 1)
        errors.push(
          label +
            " overflows by " +
            (scroll.scrollWidth - scroll.clientWidth) +
            "px",
        );
      const headers = [...table.tHead.rows[0].cells].map(
        (cell) => cell.textContent,
      );
      for (const row of table.tBodies[0].rows) {
        if (
          [...row.cells].some((cell, i) => cell.dataset.label !== headers[i])
        ) {
          errors.push(label + " has inconsistent desktop and mobile labels");
          break;
        }
      }
    }
    const errors = [];
    for (const table of tables) {
      const label = table.getAttribute("aria-label");
      const frame = table.closest(".grid-frame");
      if (!label || !frame || !table.parentElement.matches(".grid-scroll")) {
        errors.push(
          (label || "Unnamed table") + " lacks a labelled, scrollable frame",
        );
        continue;
      }
      const style = getComputedStyle(frame);
      if (
        style.borderTopWidth !== "1px" ||
        style.borderRadius !== style.getPropertyValue("--radius").trim() ||
        style.backgroundColor === "rgba(0, 0, 0, 0)"
      )
        errors.push(label + " does not use the shared table surface");
      if (frame.querySelectorAll(":scope > .pager").length > 1)
        errors.push(label + " has competing pagers");
      if (table.closest(".data-table")) checkRows(table, label);
    }
    return errors;
  });
  assert.deepEqual(problems, [], screen + " table layout");
};
