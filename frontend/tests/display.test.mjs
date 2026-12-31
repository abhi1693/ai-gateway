import test from "node:test";
import assert from "node:assert/strict";
import {
  aliasHref,
  bytes,
  cacheHref,
  connectionName,
  describe,
  duration,
  sourceOf,
  summarize,
  validTTL,
} from "../src/features/caching/policy.ts";
import {
  date as metricDate,
  label as statusLabel,
  ms,
  number as metricNumber,
  rating,
  usd as metricUsd,
} from "../src/features/monitoring/format.ts";
import {
  getConnections,
  source,
  subscription,
} from "../src/features/providers/connections.ts";
import {
  access,
  accounts,
  format,
  media,
  number as catalogNumber,
  page,
  providerName,
  retirementLabel,
  reviewed,
  shortDate,
  textRate,
  units,
  usd as catalogUsd,
} from "../src/features/registry/format.ts";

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

test("cache settings label their source and reject invalid lifetimes", () => {
  assert.equal(
    sourceOf({ value: "off", source: "gateway" }),
    "Disabled by gateway",
  );
  assert.equal(
    sourceOf({ value: "on", source: "workspace" }),
    "This workspace",
  );
  assert.equal(
    sourceOf({ value: "opt_in", source: "account" }),
    "From account",
  );
  const config = {
    connection_id: "memory",
    connections: [{ id: "memory", name: "Shared memory" }],
  };
  assert.equal(connectionName(config), "Shared memory");
  assert.equal(connectionName(config, "missing"), "Unavailable");
  assert.equal(aliasHref("studio"), "/aliases/studio/edit#caching");
  assert.equal(cacheHref("memory"), "/caching/memory");
  for (const [value, label] of [
    [0, "0 B"],
    [1024, "1 KiB"],
    [1536, "1.5 KiB"],
    [1048576, "1 MiB"],
  ])
    assert.equal(bytes(value), label);
  for (const ttl of [null, undefined, 1, 86400])
    assert.equal(validTTL(ttl), true);
  for (const ttl of [0, -1, 1.5, 86401, Number.NaN])
    assert.equal(validTTL(ttl), false);
});

test("monitoring distinguishes missing values from zero and rejection", () => {
  assert.equal(ms(null), "Unknown");
  assert.equal(ms(0), "0 ms");
  assert.equal(ms(1000), "1 s");
  assert.equal(rating({ accepted: null }), "Unrated");
  assert.equal(rating({ accepted: false }), "Rejected");
  assert.equal(rating({ accepted: true }), "Accepted");
});

test("monitoring labels unknown usage without hiding measured zero", () => {
  assert.equal(metricNumber(null), "Unknown");
  assert.equal(metricNumber(0), "0");
  assert.equal(metricNumber(1234.56), "1,234.6");
  assert.equal(metricUsd(null), "Unknown");
  assert.equal(metricUsd(0), "$0.00");
  assert.equal(metricUsd(0.00000001), "$0.00000001");
  assert.equal(statusLabel("provider_unavailable"), "Provider unavailable");
});

test("catalog and monitoring dates use the viewer's local time", () => {
  const previous = process.env.TZ;
  process.env.TZ = "UTC";
  try {
    const noon = Date.UTC(2026, 11, 25, 12) / 1000;
    assert.equal(shortDate(noon), "Dec 25, 12:00 PM");
    assert.equal(metricDate(noon), "Dec 25, 2026, 12:00:00 PM");
  } finally {
    if (previous === undefined) delete process.env.TZ;
    else process.env.TZ = previous;
  }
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
  assert.equal(page({}, "models"), "/models");
  assert.equal(page({}, "models", "id"), "/models/id");
  assert.equal(page({ workspace: {} }, "models", "id"), "/models/catalog/id");
  assert.equal(page({ workspace: {} }, "providers", "id"), "/providers/id");
});

test("a retirement warning applies only to the affected listings in a model row", () => {
  const active = { facts: {}, catalog: { status: "active" } };
  const deprecated = { facts: {}, catalog: { status: "deprecated" } };
  const scheduled = {
    facts: {},
    catalog: { status: "deprecated", retirement: "2031-04-12" },
  };
  const reviewedNotice = { facts: { retirement: { shutdown: "2030-02-25" } } };
  const retired = { facts: {}, catalog: { status: "retired" } };
  assert.equal(retirementLabel([active]), "");
  assert.equal(retirementLabel([deprecated]), "Deprecated");
  assert.equal(
    retirementLabel([active, deprecated]),
    "Some listings deprecated",
  );
  assert.equal(
    retirementLabel([scheduled, reviewedNotice]),
    "Scheduled for retirement",
  );
  assert.equal(retirementLabel([active, scheduled]), "Some listings retiring");
  assert.equal(retirementLabel([retired, scheduled]), "Some listings retired");
  assert.equal(retirementLabel([retired]), "Retired");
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

test("catalog text price ignores conditional rates", () => {
  const rates = [
    { direction: "input", unit: "token", variable: true },
    { direction: "input", unit: "token", tier: "priority" },
    { direction: "input", unit: "token", min_context: 32000 },
    { direction: "input", unit: "token", max_context: 128000 },
    { direction: "input", unit: "token", starts: "2026-12-01" },
    { direction: "input", unit: "token", ends: "2026-12-31" },
    { direction: "input", unit: "token", resolution: "high" },
    { direction: "input", unit: "token", quality: "premium" },
    { direction: "input", unit: "image" },
    { direction: "input", medium: "audio" },
    { direction: "input", unit: "token", price: "0.50" },
    { direction: "output", unit: "token", price: "1.00" },
  ];
  const offer = { facts: { prices: rates } };
  assert.equal(textRate(offer, "input"), rates[10]);
  assert.equal(textRate(offer, "output"), rates[11]);
  assert.equal(
    textRate({ facts: { prices: rates.slice(0, 10) } }, "input"),
    undefined,
  );
  assert.equal(textRate({ facts: {} }, "input"), undefined);
});

test("catalog media groups file formats and keeps a stable display order", () => {
  assert.deepEqual(
    media(["audio/mpeg", "application/pdf", "image/png", "audio/wav", "text"]),
    ["text", "image", "audio", "file"],
  );
  assert.equal(format("application/pdf"), "PDF");
  assert.equal(format("custom/example"), "EXAMPLE");
  assert.equal(
    providerName(
      { registry: { providers: [{ id: "local", name: "Local" }] } },
      "local",
    ),
    "Local",
  );
  assert.equal(
    providerName({ registry: { providers: [] } }, "unknown"),
    "unknown",
  );
  assert.equal(reviewed("2026-12"), "Dec 2026");
  assert.equal(reviewed("2026-12-25"), "Dec 25, 2026");
  assert.deepEqual(
    accounts(
      {
        registry: { providers: [] },
        inventory: { accounts: { model: ["west"] } },
      },
      { id: "model" },
    ),
    ["west"],
  );
  assert.deepEqual(
    accounts({ registry: { providers: [] } }, { id: "model" }),
    [],
  );
  assert.equal(catalogUsd(0.0000001), "$0.0000001");
  assert.equal(catalogNumber(12000), "12,000");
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
