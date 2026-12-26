import type { Alias } from "@/lib/api/generated";
import { imageSummary } from "@/lib/image-features";
import type { DetailItem } from "@/ui/organisms/detail";
import { automaticFailover, failoverMode, limits, limitKeys } from "./policy";

function failoverFacts(row: Alias) {
  const facts: DetailItem[] = [];
  if (row.strategy === "canary")
    facts.push(["Candidate traffic", (row.trial_percent ?? 0) + "%"]);
  if (
    row.targets.length > 1 ||
    row.targets[0]?.alias ||
    row.targets[0]?.catalog
  ) {
    const enabled = row.failover_enabled !== false && !row.require_primary;
    const policy = failoverMode(row) === "custom" ? "Custom" : "Automatic";
    const attempts =
      row.failover_attempts ?? automaticFailover.failover_attempts;
    const attemptUnit = attempts === 1 ? " attempt" : " attempts";
    facts.push([
      "Failover",
      enabled ? policy + " · " + attempts + attemptUnit : "Off",
    ]);
    if (enabled)
      facts.push([
        "Session affinity",
        row.session_affinity === false ? "Off" : "On",
      ]);
  }
  return facts;
}

function selectionFacts(row: Alias) {
  const facts: DetailItem[] = [];
  if (row.decision) {
    facts.push(
      ["Decision model", row.decision.connection + "/" + row.decision.model],
      [
        "Decision cache",
        row.decision_cache_seconds
          ? row.decision_cache_seconds + " seconds"
          : "Off",
      ],
    );
    if (row.routine_tiebreak)
      facts.push(["Routine tie preference", row.routine_tiebreak]);
  }
  if (row.fallback_model) facts.push(["Fallback model", row.fallback_model]);
  if (row.weights)
    facts.push([
      "Weights",
      Object.entries(row.weights)
        .map(([k, v]) => k + " " + v + "%")
        .join(" · "),
    ]);
  if (row.prefer_subscriptions) facts.push(["Subscriptions", "Preferred"]);
  return facts;
}

function responseFacts(row: Alias) {
  const facts: DetailItem[] = [];
  if (row.reasoning_effort || row.allow_reasoning === false)
    facts.push([
      "Reasoning effort",
      row.allow_reasoning === false ? "Blocked" : row.reasoning_effort,
    ]);
  const validation = [
    row.validate_output && "Check output",
    row.require_search && "Require search",
    row.output_schema &&
      (row.send_schema ? "Generate with saved schema" : "Saved schema"),
    row.checks?.length && row.checks.length + " field checks",
    row.evaluator && "Evaluator · " + row.evaluator.model,
    (row.max_attempts ?? 1) > 1 && "Up to " + row.max_attempts + " attempts",
  ]
    .filter(Boolean)
    .join(" · ");
  facts.push(
    ["Validation", validation || "Off"],
    ["Streaming", row.streaming === false ? "Blocked" : "Allowed"],
  );
  return facts;
}

function searchFacts(row: Alias, searxng: boolean) {
  const facts: DetailItem[] = [];
  function searchMode() {
    if (row.web_search === "enable") return "Always on";
    return row.web_search === "deny" ? "Blocked" : "On request";
  }
  facts.push(["Web search", searchMode()]);
  if (searxng && row.web_search !== "deny") {
    function searchProvider() {
      if (row.search_provider === "searxng") return "SearXNG";
      return row.search_provider === "provider"
        ? "Provider only"
        : "Gateway default";
    }
    facts.push(["Search provider", searchProvider()]);
    if (row.search_provider === "searxng")
      facts.push([
        "Search query",
        row.require_search_query
          ? "Separate query required"
          : "Latest message by default",
      ]);
  }
  return facts;
}

function limitFacts(row: Alias) {
  const facts: DetailItem[] = [];
  const budgets = [
    row.deadline_ms && row.deadline_ms + " ms",
    row.max_calls && row.max_calls + " calls",
    row.max_tokens_per_call && row.max_tokens_per_call + " tokens per call",
    row.max_searches != null && row.max_searches + " searches",
    row.max_total_tokens && row.max_total_tokens + " reported tokens",
    row.max_output_tokens && row.max_output_tokens + " output tokens",
    row.max_web_operations != null &&
      row.max_web_operations + " web operations",
    row.quota_reserve_pct && row.quota_reserve_pct + "% reserve",
    row.concurrency && row.concurrency + " in flight",
    row.strict_limits && "Strict limits",
  ]
    .filter(Boolean)
    .join(" · ");
  if (budgets) facts.push(["Request limits", budgets]);
  for (const k of limitKeys)
    if (row[k] != null) facts.push([limits[k], row[k]]);
  for (const [task, models] of Object.entries(row.task_rules ?? {}))
    facts.push(["Task · " + task, models.join(" → ")]);
  return facts;
}

export function policyFacts(row: Alias, searxng: boolean) {
  const facts = [
    ...failoverFacts(row),
    ...selectionFacts(row),
    ...responseFacts(row),
    ...searchFacts(row, searxng),
  ];
  function outputPolicy() {
    if (row.structured_output === "require") return "Required";
    return row.structured_output === "deny" ? "Blocked" : "On request";
  }
  facts.push(
    ["Structured output", outputPolicy()],
    ["Image permissions", imageSummary(row)],
  );
  return [...facts, ...limitFacts(row)];
}
