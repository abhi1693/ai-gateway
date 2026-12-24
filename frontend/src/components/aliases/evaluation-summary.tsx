"use client";

import { Table } from "@/ui/organisms/table";
import type { Row } from "./evaluation";

export function EvaluationSummary({ rows }: Readonly<{ rows: Row[] }>) {
  return (
    <Table
      label="comparisons"
      rows={[...new Set(rows.map((r) => r.target))].map((target) => {
        const group = rows.filter((r) => r.target === target);
        const valid = group.filter((r) => r.accepted);
        const times = valid.map((r) => r.elapsed_ms).sort((a, b) => a - b);
        return {
          target,
          accepted: valid.length + " / " + group.length,
          retries: group.reduce((sum, r) => sum + (r.retries ?? 0), 0),
          p95: times.length
            ? times[Math.ceil(times.length * 0.95) - 1] + " ms"
            : "—",
          tokens:
            valid.length && group.every((r) => r.tokens != null)
              ? Math.round(
                  group.reduce((sum, r) => sum + r.tokens!, 0) / valid.length,
                ).toLocaleString()
              : "Unknown",
          cost:
            valid.length && group.every((r) => r.usage_estimate_usd != null)
              ? "$" +
                (
                  group.reduce((sum, r) => sum + r.usage_estimate_usd!, 0) /
                  valid.length
                ).toFixed(8)
              : "Unknown",
        };
      })}
      empty="No trials."
      columns={[
        { label: "Target", value: (r) => r.target },
        { label: "Accepted", value: (r) => r.accepted },
        { label: "Latency p95", value: (r) => r.p95 },
        { label: "Retries", value: (r) => r.retries },
        { label: "Tokens / accepted", value: (r) => r.tokens },
        { label: "USD / accepted", value: (r) => r.cost },
      ]}
    />
  );
}
