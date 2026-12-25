"use client";

import { defaultRange } from "./shared";
import { Summary } from "./summary";

export function ExecutionCost({
  trace,
  job,
  title = "Request cost",
}: Readonly<{
  trace?: string | null;
  job?: string;
  title?: string;
}>) {
  if (!trace && !job) return null;
  return (
    <Summary
      inline
      title={title}
      filters={{
        period: "custom",
        ...defaultRange(),
        ...(trace ? { trace_id: trace } : { job_id: job }),
      }}
    />
  );
}
