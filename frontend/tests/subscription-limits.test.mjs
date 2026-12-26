import assert from "node:assert/strict";
import test from "node:test";
import {
  editedLimits,
  usage,
} from "../src/features/costs/budgets/subscription-limits.ts";

const current = { caps: { 5: 20, 30: 50, 1440: 70 }, tracking: { 30: 50 } };
const periods = new Set(["5", "30", "1440", "10080"]);
function inputs() {
  const values = new FormData();
  for (const [minutes, amount] of Object.entries(current.caps)) {
    values.set(minutes, String(amount));
    values.set("policy-" + minutes, minutes === "30" ? "track" : "enforce");
  }
  values.set("10080", "");
  return values;
}

test("blank periods remove both kinds of limit without affecting other windows", () => {
  const values = inputs();
  values.set("30", "");
  values.set("5", "");
  const result = editedLimits(values, periods, current);
  assert.deepEqual(result.changes, new Set(["deleted"]));
  assert.deepEqual(result.enforced, { 1440: 70 });
  assert.deepEqual(result.tracked, {});
  assert.deepEqual(current.tracking, { 30: 50 });
});

test("moving a limit without changing its percentage is an update, not a deletion", () => {
  const values = inputs();
  assert.equal(editedLimits(values, periods, current).changes.size, 0);
  values.set("policy-30", "enforce");
  values.set("policy-5", "track");
  const result = editedLimits(values, periods, current);
  assert.deepEqual(result.changes, new Set(["updated"]));
  assert.deepEqual(result.tracked, { 5: 20 });
  assert.deepEqual(result.enforced, { 30: 50, 1440: 70 });
});

test("editing all periods records a creation, a deletion and a changed percentage separately", () => {
  const values = inputs();
  values.set("5", "33");
  values.set("1440", "");
  values.set("10080", "99");
  values.set("policy-10080", "track");
  const result = editedLimits(values, periods, current);
  assert.deepEqual(result.changes, new Set(["created", "deleted", "updated"]));
  assert.deepEqual(result.enforced, { 5: 33 });
  assert.deepEqual(result.tracked, { 30: 50, 10080: 99 });
});

test("a window needs current measurements from every matching source", () => {
  const fresh = { minutes: 5, used_percent: 0, resets_at: 200 };
  assert.deepEqual(usage(undefined, "5", 100), {});
  assert.deepEqual(usage([fresh], "15", 100), {});
  assert.deepEqual(usage([fresh], "5", 200), {});
  assert.deepEqual(
    usage([fresh, { minutes: 5, used_percent: null }], "5", 100),
    {},
  );
  assert.deepEqual(usage([fresh, { ...fresh, resets_at: 99 }], "5", 100), {});
  assert.deepEqual(
    usage([fresh, { minutes: 15, used_percent: null }], "5", 100),
    { used: 0, reset: 200 },
  );
});

test("reset time belongs to the highest usage, with the first report breaking ties", () => {
  const low = { minutes: 5, used_percent: 12, resets_at: 200 };
  const high = { minutes: 5, used_percent: 85, resets_at: 300 };
  const tie = { ...high, resets_at: 250 };
  assert.deepEqual(usage([low, high, tie], "5", 100), { used: 85, reset: 300 });
  assert.deepEqual(usage([high, low], "5", 100), { used: 85, reset: 300 });
  assert.deepEqual(usage([{ minutes: 5, used_percent: 1 }], "5", 100), {
    used: 1,
    reset: undefined,
  });
});
