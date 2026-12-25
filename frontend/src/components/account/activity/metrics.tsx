"use client";

import { price } from "@/components/monitoring/report";
import { Sparkline } from "@/ui/organisms/sparkline";
import type { ActivityReport, Usage } from "@/lib/api/generated";
import { number } from "@/components/monitoring/format";
import { compact } from "./metrics-config";

export function Metrics({ data }: Readonly<{ data: ActivityReport }>) {
  function metric(
    label: string,
    read: (m: Usage) => number | null,
    display: (n: number) => string = compact,
    hint?: string,
  ) {
    const value = read(data.current);
    const previous = data.previous && read(data.previous);
    const change =
      !hint && value != null && previous != null && previous > 0
        ? Math.round((value / previous - 1) * 100)
        : null;
    const missing = value == null ? "Not reported" : "No prior data";
    const sign = change != null && change > 0 ? "+" : "";
    return (
      <div className="activity-metric" title={hint}>
        <dt>{label}</dt>
        <dd>
          <span>{value == null ? "—" : display(value)}</span>
          <Sparkline values={data.trend.map(read)} />
        </dd>
        <dd className="activity-metric-note">
          <small>
            {change != null
              ? sign + change + "% vs. previous"
              : (hint ?? missing)}
          </small>
        </dd>
      </div>
    );
  }
  return (
    <dl className="activity-metrics">
      {metric("Requests", (m) => m.requests)}
      {metric(
        "Token volume",
        (m) => (m.reported ? m.tokens : null),
        compact,
        data.current.reported && data.current.reported < data.current.calls
          ? "Partial usage"
          : undefined,
      )}
      {metric("Known API spend", (m) => m.estimated_usd, price)}
      {metric(
        "Cached input",
        (m) => (m.cache_input ? (100 * m.cached_tokens) / m.cache_input : null),
        (n) => number(n) + "%",
        "Of cache-aware inputs",
      )}
      {metric(
        "Completion rate",
        (m) => (m.requests ? (100 * m.completed) / m.requests : null),
        (n) => number(n) + "%",
        number(data.current.completed) + " completed",
      )}
    </dl>
  );
}
