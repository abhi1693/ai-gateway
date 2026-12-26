import assert from "node:assert/strict";
import test from "node:test";
import {
  effective,
  gateway,
  summarize,
  workspace,
  describe,
} from "../src/features/caching/policy.ts";

const config = {
  gateway: {
    response_cache_policy: "on",
    prompt_cache_policy: "on",
    response_cache_ttl_seconds: 1800,
  },
  account: { ttl_seconds: 900 },
  defaults: { ttl_seconds: 600 },
  connection_id: "shared",
};
const direct = { targets: [{ connection: "main", catalog: true }] };
const writable = { prompt: { allow_explicit_writes: true } };
const root = { cache: writable, targets: [{ alias: "child" }] };

test("opt-in defaults require the entry alias to opt in, and inherited restrictions cannot be undone", () => {
  assert.deepEqual(gateway({}), {
    prompt: { source: "gateway", value: "opt_in" },
    response: { source: "gateway", value: "opt_in" },
    ttl: 300,
    mode: "exact",
  });
  const inherited = {
    ...config,
    gateway: {},
    defaults: { prompt: "opt_in", response: "inherit" },
  };
  assert.equal(
    describe(effective(direct, inherited)),
    "Responses off · Prompt reuse off",
  );
  const local = {
    ...direct,
    cache: {
      response: { policy: "on", ttl_seconds: 45 },
      prompt: { policy: "on", allow_explicit_writes: true },
    },
  };
  assert.equal(
    describe(effective(local, inherited)),
    "Exact · 45 seconds · Prompt writes allowed",
  );
  const locked = {
    ...config,
    account: { prompt: "off", response: "off" },
    defaults: { response: "on", prompt: "on" },
  };
  assert.equal(workspace(locked).prompt.source, "account");
  assert.equal(
    describe(effective(local, locked)),
    "Responses off · Prompt reuse off",
  );
});

test("deduplication and denied prompt writes survive a more permissive grandchild", () => {
  const graph = {
    child: {
      targets: [{ alias: "grandchild" }],
      cache: {
        response: {
          mode: "deduplicate",
          ttl_seconds: 60,
          connection_id: "shared",
        },
        prompt: { allow_explicit_writes: false },
      },
    },
    grandchild: {
      ...direct,
      cache: { ...writable, response: { mode: "exact", ttl_seconds: 500 } },
    },
  };
  const summary = summarize(root, graph, config);
  assert.equal(summary.nested[0].path, "child → grandchild → main/*");
  assert.equal(summary.policy.ttl, 60);
  assert.equal(describe(summary.policy), "Deduplicate only · Prompt reuse on");
  assert.equal(summary.kept, false);
  assert.equal(summary.varies, false);
  assert.equal(summary.entry.mode, "exact");
  assert.equal(summary.entry.writes, true);
});

test("a child with a different connection disables response reuse only on that path", () => {
  const alias = {
    ...root,
    targets: [{ alias: "external" }, { alias: "short" }, { alias: "normal" }],
  };
  const graph = {
    external: { ...direct, cache: { response: { connection_id: "other" } } },
    short: { ...direct, cache: { response: { ttl_seconds: 15 } } },
    normal: direct,
  };
  const summary = summarize(alias, graph, config);
  assert.deepEqual(
    summary.nested.map((r) => describe(r.policy)),
    [
      "Responses off · Prompt writes allowed",
      "Exact · 15 seconds · Prompt writes allowed",
      "Exact · 10 minutes · Prompt writes allowed",
    ],
  );
  assert.equal(summary.kept, true);
  assert.equal(summary.varies, true);
  assert.equal(summary.promptVaries, false);
  assert.equal(
    summarize({ ...alias, targets: alias.targets.slice(1) }, graph, config)
      .varies,
    true,
  );
});

test("search and classifier requirements distinguish prompt reuse from replay", () => {
  const reviewer = { connection: "main", model: "m", criteria: "safe" };
  for (const policy of [
    { decision: { connection: "main", model: "m" } },
    { evaluator: reviewer },
  ]) {
    assert.equal(
      describe(effective({ ...direct, ...policy }, config)),
      "Responses off · Prompt reuse on",
    );
  }
  for (const search of [{ web_search: "enable" }, { require_search: true }]) {
    const graph = {
      child: { ...search, targets: [{ alias: "leaf" }] },
      leaf: direct,
    };
    const summary = summarize(root, graph, config);
    assert.equal(describe(summary.policy), "Live search · No cache reuse");
    assert.equal(summary.kept, false);
    assert.equal(summary.policy.writes, false);
    assert.equal(effective({ ...root, ...search }, config).prompt, false);
  }
  assert.equal(
    effective({ ...direct, enabled: false }, config).response,
    false,
  );
});

test("branch policies respect pinned aliases, disabled routes, the nesting limit, and empty drafts", () => {
  const nested = {
    targets: [
      { alias: "child", model: "small" },
      { alias: "missing" },
      { alias: "blocked" },
      {},
      { connection: "unused", enabled: false },
    ],
  };
  const graph = {
    child: {
      targets: [
        { alias: "next" },
        { alias: "missing" },
        { connection: "fast", model: "large" },
        { connection: "slow", model: "small" },
      ],
    },
    next: { targets: [{ alias: "leaf" }] },
    leaf: { targets: [{ alias: "extra" }, { connection: "last" }] },
    extra: direct,
    blocked: { ...direct, enabled: false },
  };
  const result = summarize(nested, graph, config);
  assert.deepEqual(
    result.nested.map((r) => r.path),
    ["child → next → leaf → last/small", "child → slow/small"],
  );
  assert.equal(result.varies, false);
});

test("disabled entry settings and local opt-outs never inherit wider child access", () => {
  const graph = {
    child: {
      ...direct,
      cache: { response: { policy: "off" }, prompt: { policy: "off" } },
    },
  };
  const summary = summarize(
    { ...root, targets: [{ alias: "child" }, { connection: "direct" }] },
    graph,
    config,
  );
  assert.equal(summary.varies, true);
  assert.equal(summary.writeVaries, true);
  assert.equal(summary.promptVaries, true);
  assert.equal(describe(summary.policy), "Responses off · Prompt reuse off");
  const denied = summarize(
    { ...root, cache: graph.child.cache },
    { child: { ...direct, cache: writable } },
    config,
  );
  assert.equal(denied.kept, false);
  assert.equal(denied.policy.writes, false);
});
