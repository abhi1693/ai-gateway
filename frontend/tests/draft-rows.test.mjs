import assert from "node:assert/strict";
import test from "node:test";
import { draftRows } from "../src/ui/draft-rows.ts";

test("draft row identity survives immutable edits even when the field values are identical", () => {
  const rows = draftRows();
  const left = { name: "" },
    right = { name: "" };
  const errors = new Map([
    [rows.key(left), "Check the account"],
    [rows.key(right), "Choose a target"],
  ]);
  const edited = rows.replace(right, { name: "model" });
  const cleared = rows.replace(edited, { name: "" });
  assert.equal(errors.get(rows.key(cleared)), "Choose a target");
  assert.equal(errors.get(rows.key(left)), "Check the account");
  assert.equal(errors.has(rows.key({ name: "" })), false);
});
