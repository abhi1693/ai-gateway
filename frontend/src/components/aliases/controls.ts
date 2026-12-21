import type { Alias, AliasStrategy } from "@/lib/api/generated";
import { imageKeys } from "@/components/image-features";
import { balanced, limitKeys } from "./policy";
import { rotation, scored } from "./strategies";

export type Failure = NonNullable<Alias["escalate_on"]>[number];
export type Rules = [string, string[]][];
export type EditorProps = {
  alias: Alias;
  change: (values: Partial<Alias>) => void;
};

export const budgets = [
  ["max_output_tokens", "Output tokens per answer", 1, 131072],
  ["max_calls", "Model calls", 1, 7],
  ["max_tokens_per_call", "Reported tokens per call", 1, 1000000000],
  ["max_total_tokens", "Total reported tokens", 1, 1000000000],
  ["max_searches", "Web searches", 0, 1000],
  ["max_web_operations", "Web operations", 0, 1000],
  ["deadline_ms", "Request deadline (ms)", 100, 3600000],
  ["quota_reserve_pct", "Keep quota in reserve (%)", 0, 99],
  ["concurrency", "Concurrent requests", 1, 256],
] as const;

export function changeStrategy(
  alias: Alias,
  strategy: AliasStrategy,
): Partial<Alias> {
  let targets = alias.targets;
  if (
    (rotation(strategy) || strategy === "failover" || strategy === "canary") &&
    targets.length === 1
  )
    targets = [...targets, {}];
  // Keep configured routes until the user chooses which one to keep.
  if (strategy === "direct")
    targets = targets.filter((t, i) => !i || t.connection || t.alias);
  return { strategy, targets };
}

export function checksAnswers(alias: Alias, schema: string | null) {
  return !!(
    alias.validate_output ||
    alias.structured_output === "require" ||
    alias.require_search ||
    schema?.trim() ||
    alias.checks?.length ||
    alias.evaluator
  );
}

export function settingCounts(
  alias: Alias,
  rules: Rules,
  schema: string | null,
) {
  const responses =
    [
      (alias.web_search ?? "allow") !== "allow" || !!alias.search_provider,
      alias.require_search,
      (alias.structured_output ?? "allow") !== "allow",
      alias.streaming === false,
      alias.allow_reasoning === false,
      alias.reasoning_effort,
      alias.validate_output,
      schema !== null,
      alias.evaluator,
      (alias.max_attempts ?? 1) > 1 && checksAnswers(alias, schema),
      ...imageKeys.map((key) => alias[key] === false),
    ].filter(Boolean).length + (alias.checks?.length ?? 0);
  const limits =
    limitKeys.filter((key) => alias[key] != null).length +
    budgets.filter(([key]) =>
      key === "quota_reserve_pct" ? !!alias[key] : alias[key] != null,
    ).length +
    (alias.strict_limits ? 1 : 0);
  const { response = {}, prompt = {} } = alias.cache ?? {};
  const caching = [
    response.policy && response.policy !== "inherit",
    response.mode,
    response.connection_id,
    response.ttl_seconds,
    prompt.policy && prompt.policy !== "inherit",
    prompt.allow_explicit_writes != null,
  ].filter(Boolean).length;
  return { responses, rules: rules.length, limits, caching };
}

// Keep settings in the draft while switching strategies. Submit only the
// options that apply to the selected route.
export function buildAlias(
  draft: Alias,
  rules: Rules,
  schema: string | null,
  output: Alias["output_schema"],
  checks: Alias["checks"],
): Alias {
  const strategy = draft.strategy ?? "direct";
  const intent = strategy === "intent";
  const failover = strategy === "failover";
  const weighted = failover && !!draft.weighted_fallbacks;
  const attempts = checksAnswers(draft, schema) ? (draft.max_attempts ?? 1) : 1;
  return {
    ...draft,
    strategy,
    description: draft.description?.trim() ?? "",
    require_primary: failover && !!draft.require_primary,
    weighted_fallbacks: weighted,
    targets: draft.targets.map((t, i) => ({
      ...t,
      weight:
        strategy === "weighted_round_robin" || (weighted && i > 0)
          ? (t.weight ?? 1)
          : 1,
    })),
    trial_percent: strategy === "canary" ? (draft.trial_percent ?? 0) : 0,
    weights: strategy === "custom" ? (draft.weights ?? balanced) : null,
    prefer_subscriptions: scored(strategy) && !!draft.prefer_subscriptions,
    fallback_model:
      strategy === "fastest" || strategy === "highest_throughput"
        ? draft.fallback_model || null
        : null,
    task_rules: Object.fromEntries(rules),
    decision: intent ? draft.decision : null,
    task_only: intent && !!draft.task_only,
    routine_tiebreak: intent ? draft.routine_tiebreak || null : null,
    decision_cache_seconds: intent ? (draft.decision_cache_seconds ?? 0) : 0,
    output_schema: output,
    send_schema: !!schema?.trim() && !!draft.send_schema,
    checks,
    evaluator: draft.evaluator
      ? { ...draft.evaluator, criteria: draft.evaluator.criteria.trim() }
      : null,
    max_attempts: attempts,
    escalate_on: attempts > 1 ? (draft.escalate_on ?? null) : null,
    quota_reserve_pct: draft.quota_reserve_pct ?? 0,
  };
}
