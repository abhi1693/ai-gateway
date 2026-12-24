import assert from "node:assert/strict";
import test from "node:test";
import {
  matchBudget,
  params,
  readCostFilters,
} from "../src/components/costs/report/filters.ts";
import { hasSpend, known, usd } from "../src/components/costs/spend.ts";

const workspace = "ab".repeat(16);
test("account reports round-trip a workspace drill-down without allowing workspace reconciliation", () => {
  const f = {
    group: "workspace",
    period: "7d",
    workspace_id: workspace,
    model: "a/b + c",
    traffic: "evaluation",
    job_id: workspace,
  };
  assert.deepEqual(readCostFilters(params(f, "calls"), false), {
    f,
    section: "calls",
  });
  assert.deepEqual(readCostFilters(params(f, "statements"), false), {
    f,
    section: "summary",
  });
  assert.deepEqual(readCostFilters(params(f, "statements"), true), {
    section: "statements",
    f: {
      group: "provider",
      period: "7d",
      model: f.model,
      traffic: f.traffic,
      job_id: workspace,
    },
  });
});
test("cost filter defaults do not admit inherited property names or malformed IDs", () => {
  const query = params(
    {
      group: "constructor",
      period: "toString",
      trace_id: "bad",
      job_id: "1",
      workspace_id: "X".repeat(32),
      traffic: "unknown",
      provider: "p".repeat(257),
      alias: "",
      source: null,
      role: undefined,
    },
    "constructor",
  );
  assert.deepEqual(readCostFilters(query, false), {
    section: "summary",
    f: { group: "workspace", period: "month" },
  });
  assert.deepEqual(readCostFilters("", true).f, {
    group: "provider",
    period: "month",
  });
  assert.equal(
    params({ alias: "", role: undefined, provider: null }),
    "?view=costs",
  );
});
test("custom periods require both whole timestamps and a positive duration", () => {
  for (const range of [
    "end=10",
    "start=&end=10",
    "start=+&end=10",
    "start=10",
    "start=-1&end=1",
    "start=2&end=2",
    "start=0.5&end=2",
    "start=1&end=1.5",
    "start=1&end=100000000001",
  ]) {
    assert.deepEqual(
      readCostFilters("?period=custom&" + range, false).f,
      { group: "workspace", period: "month" },
      range,
    );
  }
  const f = {
    group: "model",
    period: "custom",
    start: 0,
    end: 10,
    traffic: "live",
    trace_id: workspace,
  };
  assert.deepEqual(readCostFilters(params(f), true).f, f);
});
test("budget matching respects scope, period, provider and additional dimensions", () => {
  const account = { period: "month", scope: "account" };
  const scoped = { ...account, scope: "workspace", subject: workspace };
  const model = {
    ...account,
    scope: "model",
    subject: "chat",
    provider: "local",
  };
  assert.ok(matchBudget(account, {}, false));
  assert.ok(!matchBudget(account, {}, true));
  assert.ok(matchBudget(scoped, { traffic: "live" }, true));
  assert.ok(matchBudget(scoped, { workspace_id: workspace }, false));
  assert.ok(!matchBudget(scoped, { workspace_id: "other" }, false));
  assert.ok(!matchBudget(scoped, { model: "chat" }, true));
  assert.ok(
    matchBudget(
      model,
      { model: "chat", provider: "local", traffic: "all" },
      true,
    ),
  );
  assert.ok(!matchBudget(model, { model: "chat", provider: "cloud" }, true));
  assert.ok(
    !matchBudget(model, { model: "chat", provider: "local", alias: "x" }, true),
  );
  assert.ok(!matchBudget({ ...account, period: "day" }, {}, false));
  assert.ok(!matchBudget({ ...account, period_count: 2 }, {}, false));
});
test("spend labels distinguish free, unpriced and non-metered calls", () => {
  assert.equal(known({ subscription: true }), "Subscription");
  assert.equal(known({ local: true }), "Local");
  assert.equal(
    known({ local: true, subscription: true, calls: 2 }),
    "Unmetered",
  );
  assert.equal(known({ calls: 0 }), "No calls");
  assert.equal(known({ metered: true, priced: 0, known: "0" }), "Unpriced");
  assert.equal(known({ metered: true, priced: 1, known: "0" }), "$0.00");
  assert.equal(
    known({ metered: true, priced: 0, known: "0.000000000001" }),
    "$0.000000000001",
  );
  assert.equal(usd(null), "—");
  assert.equal(usd(-1.23456), "-$1.2346");
  assert.equal(usd("0.01234567"), "$0.012346");
  assert.equal(hasSpend(), false);
  assert.equal(hasSpend({ known: "0", priced: 1 }), true);
  assert.equal(hasSpend({ known: "0.01", priced: 0 }), true);
  assert.equal(hasSpend({ known: "0", priced: 0 }), false);
});
