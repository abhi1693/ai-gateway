import test from "node:test";
import assert from "node:assert/strict";
import {
  describe,
  duration,
  summarize,
} from "../src/components/caching/policy.ts";
import { ms, rating } from "../src/components/monitoring/format.ts";
import {
  getConnections,
  source,
  subscription,
} from "../src/components/providers/connections.ts";
import { access, page, units } from "../src/components/registry/format.ts";

test("cache durations use the largest exact time unit", () => {
  for (const [seconds, label] of [
    [1, "1 second"],
    [61, "61 seconds"],
    [60, "1 minute"],
    [5400, "90 minutes"],
    [3600, "1 hour"],
    [7200, "2 hours"],
  ])
    assert.equal(duration(seconds), label);
  const policy = { response: true, mode: "exact", ttl: 120, prompt: true };
  assert.equal(describe(policy), "Exact · 2 minutes · Prompt reuse on");
  assert.equal(
    describe({ ...policy, search: true }),
    "Live search · No cache reuse",
  );
  assert.equal(
    describe({ ...policy, mode: "deduplicate", writes: true }),
    "Deduplicate only · Prompt writes allowed",
  );
  assert.equal(
    describe({ response: false, prompt: false }),
    "Responses off · Prompt reuse off",
  );
});

test("monitoring distinguishes missing values from zero and rejection", () => {
  assert.equal(ms(null), "Unknown");
  assert.equal(ms(0), "0 ms");
  assert.equal(ms(1000), "1 s");
  assert.equal(rating({ accepted: null }), "Unrated");
  assert.equal(rating({ accepted: false }), "Rejected");
  assert.equal(rating({ accepted: true }), "Accepted");
});

test("connection labels and kinds agree for each credential type", () => {
  const rows = getConnections({
    subscriptions: ["sub"],
    providers: {
      first: { provider_id: "other", oauth: true, has_key: true },
      second: { provider_id: "other", has_key: true },
      third: { provider_id: "local" },
    },
    managed_accounts: ["managed"],
  });
  assert.deepEqual(
    rows.map((c) => [c.kind, c.auth, source(c)]),
    [
      ["oauth", "OAuth · ChatGPT", "codex"],
      ["oauth", "OAuth", "provider"],
      ["api_key", "API key", "provider"],
      ["keyless", "No key", "provider"],
      ["managed", "Operator managed", "codex"],
    ],
  );
  assert.equal(subscription(rows[0]), true);
  assert.equal(subscription(rows[1]), false);
});

test("model catalog paths distinguish account and workspace scopes", () => {
  assert.equal(page({}, "models"), "/account/models");
  assert.equal(page({}, "models", "id"), "/account/models/id");
  assert.equal(page({ workspace: {} }, "models", "id"), "/models/catalog/id");
  assert.equal(page({ workspace: {} }, "providers", "id"), "/providers/id");
});

test("catalog prices distinguish subscriptions, tiers and billing units", () => {
  assert.equal(access({ channel: "subscription" }), "Subscription");
  assert.equal(access({ facts: { tier: "priority" } }), "API · priority");
  assert.equal(access({ facts: {} }), "API");
  for (const [unit, label] of [
    ["character", "1M characters"],
    ["search", "1K searches"],
    ["image", "image"],
    ["token", "1M tokens"],
    [undefined, "1M tokens"],
  ])
    assert.equal(units({ unit }), label);
});

test("nested aliases restrict cache lifetimes without changing sibling paths", () => {
  const config = {
    gateway: { response_cache_policy: "on" },
    account: { prompt: "on" },
    defaults: { ttl_seconds: 3600 },
    connection_id: "shared",
  };
  const root = {
    cache: { prompt: { allow_explicit_writes: true } },
    targets: [
      { alias: "child", model: "a" },
      { connection: "other" },
      { alias: "disabled" },
    ],
  };
  const graph = {
    child: {
      cache: { response: { ttl_seconds: 90 }, prompt: { policy: "off" } },
      targets: [
        { connection: "direct" },
        { connection: "wrong", model: "b" },
        { alias: "child" },
      ],
    },
    disabled: { enabled: false, targets: [{ connection: "disabled" }] },
  };
  const summary = summarize(root, graph, config);
  assert.deepEqual(
    summary.nested.map(({ path }) => path),
    ["child → direct/a", "other/*"],
  );
  assert.equal(summary.varies, true);
  assert.equal(summary.promptVaries, true);
  assert.equal(summary.writeVaries, true);
  assert.equal(
    describe(summary.nested[0].policy),
    "Exact · 90 seconds · Prompt reuse off",
  );
  assert.equal(
    describe(summary.nested[1].policy),
    "Exact · 1 hour · Prompt writes allowed",
  );
});

test("a workspace cannot re-enable caching disabled by the gateway", () => {
  const config = {
    gateway: { response_cache_policy: "off" },
    account: { response: "on" },
    defaults: { response: "on" },
  };
  const summary = summarize(
    { cache: { response: { policy: "on" } }, targets: [] },
    {},
    config,
  );
  assert.equal(summary.kept, false);
  assert.equal(summary.entry.response, false);
  assert.equal(summary.varies, false);
  assert.equal(describe(summary.policy), "Responses off · Prompt reuse off");
});
