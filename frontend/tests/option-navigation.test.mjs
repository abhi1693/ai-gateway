import assert from "node:assert/strict";
import test from "node:test";
import { comboAction, nextOption } from "../src/ui/option-navigation.ts";

test("workspace search enters at either end and wraps between links", () => {
  assert.equal(nextOption(3, -1, 1), 0);
  assert.equal(nextOption(3, -1, -1), 2);
  assert.equal(nextOption(3, 2, 1), 0);
  assert.equal(nextOption(3, 0, -1), 2);
  assert.equal(nextOption(0, -1, 1), -1);
});
test("combobox navigation skips disabled options in both directions", () => {
  const disabled = (i) => i === 0 || i === 2;
  assert.equal(nextOption(4, -1, 1, disabled), 1);
  assert.equal(nextOption(4, 1, 1, disabled), 3);
  assert.equal(nextOption(4, 3, -1, disabled), 1);
  assert.equal(nextOption(4, 1, -1, disabled), 3);
  assert.equal(
    nextOption(3, 1, 1, () => true),
    -1,
  );
});
test("combobox keeps text editing and focus traversal separate from selection", () => {
  for (const [key, closed, open, searching] of [
    ["Enter", "open", "select", "select"],
    ["Tab", null, "leave", "leave"],
    ["Escape", null, "dismiss", "dismiss"],
    ["Home", null, "first", null],
    ["End", null, "last", null],
    ["ArrowUp", "previous", "previous", "previous"],
    ["ArrowDown", "next", "next", "next"],
    ["a", null, null, null],
  ]) {
    assert.equal(comboAction(key, false, false), closed, key);
    assert.equal(comboAction(key, true, false), open, key);
    assert.equal(comboAction(key, true, true), searching, key);
  }
});
