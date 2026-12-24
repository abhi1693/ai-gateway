"use client";

import type { Usage } from "@/lib/api/generated";
import { number } from "@/components/monitoring/format";
import type { Measure } from "./metrics-config";

export function Coverage({
  usage,
  metric,
}: Readonly<{ usage: Usage; metric: Measure }>) {
  if (!usage.calls) return null;
  if (metric === "tokens" && usage.reported < usage.calls)
    return (
      <small>
        Token counts reported for {number(usage.reported)} of{" "}
        {number(usage.calls)} calls.
      </small>
    );
  if (metric === "requests")
    return (
      <small>Each request counts once under its final answer model.</small>
    );
  return (
    <small>
      Includes reported usage from retries, classifiers and evaluators.
    </small>
  );
}
