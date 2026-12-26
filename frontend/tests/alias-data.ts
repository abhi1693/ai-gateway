import type {
  Alias,
  AliasTarget,
  Result,
  Report,
  PlaygroundTarget,
  WorkspaceInfo,
} from "@/lib/api/generated";
import { oauthAccount } from "./app-data";

export const primary: AliasTarget = {
  connection: "main",
  model: "vendor/chat",
  weight: 3,
};
export const secondary: AliasTarget = {
  connection: "personal",
  model: "astra",
  weight: 1,
};

export function configureAlias(
  data: WorkspaceInfo,
  draft: Partial<Alias> = {},
) {
  data.providers.main = oauthAccount("openai");
  data.aliases.route = {
    strategy: "weighted_round_robin",
    targets: [
      {
        ...primary,
        weight:
          draft.strategy && draft.strategy !== "weighted_round_robin" ? 1 : 3,
      },
      secondary,
    ],
    ...draft,
  };
}

export const targets: PlaygroundTarget[] = [
  { id: "route", is_alias: true, owned_by: "router" },
  { id: "personal/astra", is_alias: false, owned_by: "personal" },
];

export function result(fields: Partial<Result> = {}): Result {
  return {
    executed: true,
    status: 200,
    accepted: true,
    elapsed_ms: 20,
    ...fields,
  };
}

export function aliasReport(
  name: string,
  alias: Alias,
  id: string,
  now: number,
): Report {
  const metrics = {
    requests: 10,
    completed: 9,
    retries: 1,
    recovered: 1,
    timed_out: 1,
    cancelled: 0,
    checked: 9,
    invalid: 1,
    unchecked: 0,
    rated: 7,
    accepted: 6,
    p50_ms: 144,
    p95_ms: 630,
    p99_ms: 709,
    p95_router_ms: 20,
    decision_hits: 2,
    unknown_usage: 0,
    tokens: 810,
    cached_input_tokens: 180,
    reasoning_tokens: 60,
    classifier_tokens: 44,
    evaluator_tokens: 0,
    web_operations: 3,
    searches: 2,
    usage_estimate_usd: null,
    tokens_per_accepted: null,
    usd_per_accepted: null,
  };
  return {
    policy_id: "c19ca9a0",
    days: 7,
    truncated: false,
    metrics,
    variants: {},
    models: { [id]: metrics },
    versions: [
      {
        revision: 4,
        policy_id: "c19ca9a0",
        created: now,
        alias: alias,
      },
      {
        revision: 3,
        policy_id: "e31bd430",
        created: now - 60,
        alias: { strategy: "balanced", targets: [{ alias: "openai" }] },
      },
    ],
    recent: [
      {
        trace_id: "0123456789abcdef0123456789abcdef",
        created: now,
        policy_id: "c19ca9a0",
        requested: name,
        outcome: "completed",
        model: id,
        effort: "high",
        latency_ms: 170,
        tokens: 81,
        attempts: 1,
        accepted: true,
      },
    ],
    recommendations: [],
  };
}
