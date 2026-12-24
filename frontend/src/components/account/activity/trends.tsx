"use client";

import { controlsFor } from "@/components/monitoring/report";
import { UsageChart } from "@/ui/organisms/usage-chart";
import type { ActivityReport, Usage } from "@/lib/api/generated";
import { type Filters, compact } from "./metrics-config";

function apiCalls(m: {
  calls: number;
  local?: number;
  subscriptions?: number;
}) {
  return Math.max(0, m.calls - (m.subscriptions ?? 0) - (m.local ?? 0));
}

export function Trends({
  data,
  scope,
}: Readonly<{
  data: ActivityReport;
  scope: Filters;
}>) {
  const chart = (
    title: string,
    read: Record<string, (value: Usage) => number>,
    empty?: string,
  ) => (
    <section className="account-panel">
      <h2>{title}</h2>
      {empty ? (
        <div className="chart-empty">{empty}</div>
      ) : (
        <UsageChart
          name={title}
          {...controlsFor(data, scope)}
          format={compact}
          series={Object.entries(read).map(([label, fn]) => ({
            label,
            values: data.trend.map(fn),
          }))}
        />
      )}
    </section>
  );
  return (
    <div className="activity-grid">
      {chart("Request outcomes", {
        Completed: (r) => r.completed,
        "Other outcomes": (r) => r.requests - r.completed,
      })}
      {chart(
        "Token breakdown",
        {
          "Uncached input": (r) =>
            Math.max(0, r.input_tokens - r.cached_tokens),
          "Cached input": (r) => r.cached_tokens,
          Output: (r) => r.output_tokens,
        },
        data.current.reported ? undefined : "No token counts were reported.",
      )}
      {chart("Provider calls", {
        API: (r) => apiCalls(r),
        Subscription: (r) => r.subscriptions,
        Local: (r) => r.local ?? 0,
      })}
      {chart(
        "Decision cache",
        {
          "Cache hits": (r) => r.decision_hits,
          "Cache misses": (r) => r.lookups - r.decision_hits,
        },
        data.current.lookups
          ? undefined
          : "No decision cache lookups in this period.",
      )}
    </div>
  );
}
