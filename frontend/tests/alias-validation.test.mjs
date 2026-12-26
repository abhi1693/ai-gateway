import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import test from "node:test";

// Resolve the app's TypeScript imports directly so Node reports the source files.
const source = new URL("../src/", import.meta.url);
const hooks = registerHooks({
  resolve(specifier, context, next) {
    if (context.parentURL?.startsWith(source.href)) {
      if (specifier.startsWith("@/"))
        return next(new URL(specifier.slice(2) + ".ts", source).href, context);
      if (specifier.startsWith("./")) return next(specifier + ".ts", context);
    }
    return next(specifier, context);
  },
});
const { prepareAlias } =
  await import("../src/features/aliases/editor-validation.ts");
const { changeStrategy, settingCounts } =
  await import("../src/features/aliases/controls.ts");
const {
  aliasStatus,
  canNest,
  modelsFor,
  references,
  role,
  share,
  targetLabel,
} = await import("../src/features/aliases/graph.ts");
const { failoverMode } = await import("../src/features/aliases/policy.ts");
hooks.deregister();

const primary = { connection: "main", model: "fast" };
const backup = { connection: "backup", model: "deep" };
const pair = [primary, backup];
const decision = { connection: "main", model: "fast" };
const evaluator = { ...decision, criteria: "  cite evidence  " };

function prepare(alias, options = {}) {
  return prepareAlias({
    alias: { targets: [primary], ...alias },
    name: "route",
    graph: {},
    editing: false,
    catalog: [
      { source: "provider/main", models: { fast: "enabled", old: "hidden" } },
    ],
    models: ["fast", "deep"],
    decisionModels: ["fast"],
    rules: [],
    schema: null,
    form: { querySelector: () => null },
    values: new FormData(),
    ...options,
  });
}

test("alias names reject reserved names and collisions only on creation", () => {
  const graph = { route: { targets: [primary] } };
  for (const name of [" ", "bad/name", "a".repeat(49), "add", "route"])
    assert.equal(prepare({}, { name, graph }).field, "alias-name", name);
  assert.equal(prepare({}, { graph, editing: true }).strategy, "direct");
});

test("routing errors identify the target or strategy that needs correction", () => {
  for (const [field, alias] of [
    ["alias-strategy", { targets: pair }],
    ["add-target", { strategy: "round_robin" }],
    ["add-target", { strategy: "failover" }],
    ["enabled-0", { targets: [{ ...primary, enabled: false }] }],
    [
      "enabled-1",
      { strategy: "canary", targets: [primary, { ...backup, enabled: false }] },
    ],
    ["account-0", { targets: [{}] }],
    ["account-1", { strategy: "failover", targets: [primary, {}] }],
    ["account-0", { targets: [{ alias: "missing" }] }],
    ["model-0", { targets: [{ connection: "main" }] }],
    ["account-1", { strategy: "failover", targets: [primary, primary] }],
    ["decision-account", { strategy: "intent" }],
    ["decision-model", { strategy: "intent", decision: backup }],
    [
      "routine-tiebreak",
      { strategy: "intent", decision, routine_tiebreak: "gone" },
    ],
    ["fallback-model", { strategy: "fastest", fallback_model: "gone" }],
    [
      "fallback-model",
      { strategy: "highest_throughput", fallback_model: "gone" },
    ],
    ["score-quality", { strategy: "custom", weights: { quality: 99 } }],
  ])
    assert.equal(prepare(alias).field, field, JSON.stringify(alias));
});

test("nested aliases reject cycles but allow an independent child", () => {
  const alias = { targets: [{ alias: "child" }] };
  const graph = { child: { targets: [{ alias: "route" }] } };
  assert.equal(prepare(alias, { graph }).field, "account-0");
  graph.child.targets = [primary];
  assert.equal(prepare(alias, { graph }).targets[0].alias, "child");
});

test("response constraints reject conflicting requirements and unavailable evaluators", () => {
  for (const [field, alias] of [
    ["allow-reasoning", { allow_reasoning: false, reasoning_effort: "high" }],
    [
      "allow-reasoning",
      {
        allow_reasoning: false,
        targets: [{ ...primary, reasoning_effort: "low" }],
      },
    ],
    [
      "structured-output",
      { structured_output: "deny", checks: [{ operator: "exists" }] },
    ],
    ["web-search", { require_search: true, web_search: "deny" }],
    ["max_searches", { require_search: true, max_searches: 0 }],
    ["max_web_operations", { web_search: "enable", max_web_operations: 0 }],
    ["review-account", { evaluator: { ...evaluator, connection: "" } }],
    ["review-model", { evaluator: { ...evaluator, model: "old" } }],
    ["review-criteria", { evaluator: { ...evaluator, criteria: " " } }],
  ])
    assert.equal(prepare(alias).field, field, JSON.stringify(alias));
  const valid = prepare({ require_search: true, max_searches: 1, evaluator });
  assert.equal(valid.evaluator.criteria, "cite evidence");
});

test("task rules identify duplicate tasks, stale models, and empty orders", () => {
  const rule = ["extract", ["deep"]];
  for (const [field, rules] of [
    ["task-0", [[" ", ["fast"]]]],
    ["task-1", [rule, rule]],
    ["order-0-remove-1", [["extract", ["fast", "gone"]]]],
    ["order-0", [["extract", []]]],
  ])
    assert.equal(prepare({}, { rules }).field, field);
  assert.equal(
    prepare({}, { models: [], rules: [["extract", []]] }).field,
    "remove-rule-0",
  );
  assert.equal(
    prepare({ strategy: "canary", targets: pair }, { rules: [rule] }).field,
    "remove-rule-0",
  );
  assert.deepEqual(prepare({}, { rules: [rule] }).task_rules, {
    extract: ["deep"],
  });
});

test("schema and check literals accept JSON objects and scalar literals respectively", () => {
  for (const schema of ["{", "null", "false", "[]"])
    assert.equal(prepare({}, { schema }).field, "output-schema");
  const checks = [
    { operator: "equals" },
    { operator: "contains" },
    { operator: "exists" },
  ];
  const values = new FormData();
  values.set("literal-1", '"ok"');
  for (const raw of [
    "unquoted",
    "{}",
    "1e400",
    JSON.stringify("x".repeat(257)),
  ]) {
    values.set("literal-0", raw);
    assert.equal(prepare({ checks }, { values }).field, "literal-0");
  }
  values.set("literal-0", "false");
  const result = prepare({ checks }, { values, schema: '{"type":"object"}' });
  assert.deepEqual(result.output_schema, { type: "object" });
  assert.deepEqual(result.checks, [
    { ...checks[0], value: false },
    { ...checks[1], value: "ok" },
    checks[2],
  ]);
});

test("custom scoring starts balanced and field comparisons retain their input pointer", () => {
  const checks = [
    { operator: "matches_input", path: "/answer" },
    { operator: "equals_field", path: "/name", source: "/author" },
  ];
  const result = prepare({ strategy: "custom", checks });
  assert.equal(
    Object.values(result.weights).reduce((a, b) => a + b),
    100,
  );
  assert.deepEqual(result.checks, [{ ...checks[0], source: "" }, checks[1]]);
});

test("an invalid hidden input identifies the field to reveal before submission", () => {
  const form = {
    querySelector: () => ({
      id: "max_calls",
      validationMessage: "Maximum is 7",
    }),
  };
  assert.deepEqual(prepare({}, { form }), {
    field: "max_calls",
    message: "Maximum is 7",
  });
});

test("switching to direct drops empty placeholders and preserves configured routes", () => {
  const direct = { targets: [primary] };
  for (const strategy of ["canary", "failover", "weighted_round_robin"]) {
    const draft = changeStrategy(direct, strategy);
    assert.deepEqual(draft.targets, [primary, {}]);
    assert.deepEqual(changeStrategy(draft, "direct").targets, [primary]);
  }
  const targets = [...pair, { alias: "other" }];
  assert.deepEqual(changeStrategy({ targets }, "direct").targets, targets);
  assert.deepEqual(direct.targets, [primary]);
});

test("counts distinguish explicit zero limits and disabled writes from inherited settings", () => {
  const alias = {
    max_searches: 0,
    quota_reserve_pct: 0,
    strict_limits: true,
    image_editing: false,
    checks: [{ operator: "exists", path: "/ok" }],
    max_attempts: 2,
    cache: {
      response: { policy: "inherit" },
      prompt: { allow_explicit_writes: false },
    },
  };
  assert.deepEqual(settingCounts(alias, [], null), {
    responses: 3,
    limits: 2,
    rules: 0,
    caching: 1,
  });
  assert.deepEqual(settingCounts({}, [], null), {
    responses: 0,
    limits: 0,
    rules: 0,
    caching: 0,
  });
});

test("nested catalog pins narrow available models and keep disabled references visible", () => {
  const graph = {
    child: {
      targets: [{ connection: "main", catalog: true, enabled: false }, backup],
    },
    parent: { targets: [{ alias: "child", model: "fast" }] },
    missing: { targets: [{ alias: "deleted" }] },
    cycle: { targets: [{ alias: "cycle" }] },
  };
  const catalog = [
    {
      source: "provider/main",
      models: { fast: "enabled", other: "enabled", old: "disabled" },
    },
    { source: "provider/backup", models: { deep: "enabled" } },
  ];
  assert.deepEqual(modelsFor(graph.parent.targets, graph, catalog), ["fast"]);
  assert.deepEqual(modelsFor(graph.child.targets, graph, catalog), [
    "deep",
    "fast",
    "other",
  ]);
  assert.deepEqual(references(graph, "main"), ["child", "parent"]);
  assert.deepEqual(references(graph, "main", "other"), ["child"]);
  assert.deepEqual(references(graph, "backup", "deep"), ["child"]);
});

test("weighted traffic excludes disabled targets and shows small nonzero shares", () => {
  const small = { ...primary, weight: 1 };
  const large = { ...backup, weight: 2000 };
  const disabled = { ...backup, enabled: false };
  const items = [small, large, disabled];
  assert.equal(share(items, small), "<0.1%");
  assert.equal(share(items, disabled), "0%");
  assert.equal(share(items, large, false), "50%");
  assert.equal(share([primary], primary), "100%");
});

test("failover policy distinguishes an explicit opt-out from a custom retry policy", () => {
  assert.equal(failoverMode({}), "automatic");
  assert.equal(failoverMode({ failover_attempts: 2 }), "custom");
  assert.equal(
    failoverMode({ failover_enabled: false, failover_attempts: 2 }),
    "off",
  );
});

test("targets with different reasoning efforts are distinct but a shared effort conflicts", () => {
  const low = { ...primary, reasoning_effort: "low" };
  const high = { ...primary, reasoning_effort: "high" };
  const draft = { strategy: "round_robin", targets: [low, high] };
  const result = prepare(draft);
  assert.deepEqual(
    result.targets.map((t) => t.reasoning_effort),
    ["low", "high"],
  );
  assert.equal(
    prepare({ ...draft, reasoning_effort: "medium" }).field,
    "effort-0",
  );
  assert.equal(
    prepare({
      ...draft,
      enabled: false,
      targets: [primary, { ...primary, enabled: false }],
    }).field,
    "account-1",
  );
});

test("the selected routing policy determines which weights and decision settings are sent", () => {
  const targets = [
    { ...primary, weight: 3 },
    { ...backup, weight: 5 },
  ];
  const draft = {
    targets,
    weighted_fallbacks: true,
    trial_percent: 10,
    prefer_subscriptions: true,
    fallback_model: "deep",
    task_only: true,
    decision,
    decision_cache_seconds: 60,
    routine_tiebreak: "fast",
  };
  const failover = prepare({ ...draft, strategy: "failover" });
  assert.deepEqual(
    failover.targets.map((t) => t.weight),
    [1, 5],
  );
  assert.equal(failover.weighted_fallbacks, true);
  assert.equal(failover.decision, null);
  assert.equal(failover.decision_cache_seconds, 0);
  assert.equal(failover.prefer_subscriptions, false);
  const byIntent = prepare({ ...draft, strategy: "intent" });
  assert.equal(byIntent.decision_cache_seconds, 60);
  assert.equal(byIntent.routine_tiebreak, "fast");
  assert.equal(byIntent.task_only, true);
  assert.equal(byIntent.prefer_subscriptions, true);
  assert.equal(byIntent.fallback_model, null);
  assert.deepEqual(
    byIntent.targets.map((t) => t.weight),
    [1, 1],
  );
  assert.equal(
    prepare({ strategy: "intent", decision }).routine_tiebreak,
    null,
  );
  const rotated = prepare({ ...draft, strategy: "weighted_round_robin" });
  assert.deepEqual(
    rotated.targets.map((t) => t.weight),
    [3, 5],
  );
  assert.equal(rotated.trial_percent, 0);
  assert.equal(prepare({ ...draft, strategy: "canary" }).trial_percent, 10);
  assert.equal(prepare({ strategy: "canary", targets }).trial_percent, 0);
  assert.equal(
    prepare({ ...draft, strategy: "highest_throughput" }).fallback_model,
    "deep",
  );
  assert.equal(prepare({ strategy: "fastest" }).fallback_model, null);
});

test("an empty JSON schema remains an explicit requirement and preserves configured escalation", () => {
  const output = { schema: "{}" };
  const draft = {
    description: "  verify  ",
    send_schema: true,
    max_attempts: 3,
    escalate_on: ["invalid_json_object"],
  };
  assert.equal(
    prepare({ structured_output: "deny" }, output).field,
    "structured-output",
  );
  const configured = prepare(draft, output);
  assert.deepEqual(configured.output_schema, {});
  assert.equal(configured.send_schema, true);
  assert.equal(configured.description, "verify");
  assert.equal(configured.max_attempts, 3);
  assert.deepEqual(configured.escalate_on, draft.escalate_on);
  const removed = prepare(draft);
  assert.equal(removed.send_schema, false);
  assert.equal(removed.max_attempts, 1);
  assert.equal(removed.escalate_on, null);
  assert.equal(
    prepare({ require_search: true, max_attempts: 2 }).escalate_on,
    null,
  );
});

test("a JSON null or a zero may be required without treating it as missing", () => {
  const checks = [{ operator: "equals" }, { operator: "contains" }];
  const values = new FormData();
  values.set("literal-0", "null");
  values.set("literal-1", "0");
  const result = prepare({ checks }, { values });
  assert.deepEqual(
    result.checks.map((c) => c.value),
    [null, 0],
  );
});

test("nested model discovery follows only compatible pins and safe routes", () => {
  const graph = {
    fast: { targets: [primary, backup] },
    outer: { targets: [{ alias: "fast", model: "fast" }] },
    deep: { targets: [{ alias: "outer" }] },
    tooDeep: { targets: [{ alias: "deep" }] },
    missing: { targets: [{ alias: "not-here" }] },
    cyclic: { targets: [{ alias: "cyclic" }] },
  };
  const catalog = [
    {
      source: "provider/main",
      models: { fast: "enabled", hidden: "disabled" },
    },
  ];
  assert.equal(canNest(graph, "deep", "top"), true);
  assert.equal(canNest(graph, "tooDeep", "top"), false);
  assert.equal(canNest(graph, "missing", "top"), false);
  assert.deepEqual(
    modelsFor([{ alias: "cyclic" }, { alias: "unknown" }, {}], graph, catalog),
    [],
  );
  assert.deepEqual(
    modelsFor([{ alias: "outer", model: "deep" }], graph, catalog),
    [],
  );
  assert.deepEqual(
    modelsFor([{ connection: "main", catalog: true }], graph, catalog),
    ["fast"],
  );
  for (const restricted of [
    { strategy: "canary" },
    { evaluator },
    { decision },
    { task_rules: { a: ["fast"] } },
  ]) {
    assert.equal(
      canNest({ child: { ...restricted, targets: pair } }, "child", "top"),
      false,
    );
  }
});

test("alias summaries distinguish catalog pins, rollout roles and visibility", () => {
  assert.equal(aliasStatus({ enabled: false, published: false }), "Disabled");
  assert.equal(aliasStatus({ published: false }), "Internal");
  assert.equal(aliasStatus({ targets: pair }), "Published");
  assert.equal(targetLabel(primary), "main/fast");
  assert.equal(targetLabel({ connection: "main", catalog: true }), "main/*");
  assert.equal(targetLabel({ alias: "other" }), "other");
  assert.equal(targetLabel({ alias: "other", model: "deep" }), "other · deep");
  assert.equal(role("direct", 0), "Target");
  assert.equal(role("canary", 2), "Fallback 1");
  assert.equal(role("canary", 1), "Candidate");
  assert.equal(role("failover", 2), "Fallback 2");
  assert.equal(role("failover", 0), "Primary");
  assert.equal(share(pair, primary, false), "50%");
});
