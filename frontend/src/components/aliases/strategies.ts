import type { AliasStrategy, AliasTarget } from "@/lib/api/generated";

export const rotation = (s: AliasStrategy) =>
  s === "weighted_round_robin" || s === "round_robin";

export const scored = (s: AliasStrategy) =>
  !rotation(s) && !["direct", "canary", "failover"].includes(s);

export const allowsCatalog = (s: AliasStrategy) => rotation(s) || scored(s);

export const strategies: Record<AliasStrategy, string> = {
  direct: "Direct",
  failover: "Failover",
  round_robin: "Round-robin",
  weighted_round_robin: "Weighted round-robin",
  balanced: "Balanced",
  lowest_cost: "Lowest cost",
  fastest: "Fastest",
  highest_quality: "Highest quality",
  highest_throughput: "Highest throughput",
  intent: "Intent",
  canary: "Controlled rollout",
  custom: "Custom score",
};

const descriptions: Record<AliasStrategy, string> = {
  direct: "Always use the selected model or alias.",
  failover:
    "Start with the primary. If it cannot serve the request, try eligible fallbacks.",
  round_robin:
    "Take turns across available targets. Each target gets an equal share.",
  weighted_round_robin:
    "Split requests in proportion to each available target’s weight.",
  balanced:
    "Quality 30%, cost 25%, latency 20%, reliability 15% and throughput 10%. Missing metrics earn zero points.",
  intent:
    "Classify the task before ranking targets. Low confidence uses balanced scoring.",
  canary:
    "Send a percentage of traffic to the candidate. Additional targets are shared fallbacks.",
  custom:
    "Set the relative importance of each metric. Missing metrics earn zero points.",
  lowest_cost: "Compare estimated costs across targets with available prices.",
  fastest: "Prefer the lowest measured latency in the last 24 hours.",
  highest_quality: "Prefer the highest quality score among eligible models.",
  highest_throughput: "Prefer the highest measured output tokens per second.",
};

export function strategyDescription(strategy: AliasStrategy) {
  return descriptions[strategy];
}

export function incomplete(strategy: AliasStrategy, t: AliasTarget) {
  return (
    !t.alias &&
    (!t.connection || (!t.model && !(allowsCatalog(strategy) && t.catalog)))
  );
}
