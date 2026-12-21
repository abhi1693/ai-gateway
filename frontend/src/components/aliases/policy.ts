import type { Alias, Weights } from "@/lib/api/generated";

export const balanced: Weights = {
  quality: 30,
  cost: 25,
  latency: 20,
  reliability: 15,
  throughput: 10,
};

export const limits = {
  max_cost_usd: "Max estimated cost (USD)",
  max_latency_ms: "Max mean latency (ms)",
  min_success_pct: "Min success rate (%)",
  min_context: "Min context (tokens)",
  min_quality: "Min intelligence index",
};

export const limitKeys = Object.keys(limits) as (keyof typeof limits)[];

export const href = (name: string) => "/aliases/" + name;

export const automaticFailover = {
  failover_enabled: true,
  failover_attempts: 3,
  retry_rate_limits: true,
  retry_on: null,
  retry_ambiguous: false,
  session_affinity: true,
} satisfies Partial<Alias>;

export function failoverMode(alias: Alias) {
  if (alias.failover_enabled === false) return "off";
  const policy = { ...automaticFailover, ...alias };
  return (
    Object.keys(automaticFailover) as (keyof typeof automaticFailover)[]
  ).some((key) => policy[key] !== automaticFailover[key])
    ? "custom"
    : "automatic";
}
