import type { Metrics } from "@/lib/api/generated";
import { Table } from "@/ui/organisms/table";
import { ms, number } from "./format";

export function OutcomeTable({
  by,
  results,
}: Readonly<{
  by: "variant" | "model";
  results: Record<string, Metrics>;
}>) {
  const rollout = by === "variant";
  return (
    <Table
      label={rollout ? "rollout results" : "model outcomes"}
      rows={Object.entries(results)}
      empty={rollout ? "No rollout results." : "No answers."}
      columns={[
        {
          label: rollout ? "Assigned path" : "Final model",
          value: ([name]) => name,
        },
        {
          label: "Completed",
          render: ([, r]) => r.completed + " / " + r.requests,
        },
        {
          label: "Accepted",
          render: ([, r]) => (r.rated ? r.accepted + " / " + r.rated : "—"),
        },
        { label: "Latency p95", render: ([, r]) => ms(r.p95_ms) },
        {
          label: rollout ? "Tokens / accepted" : "Tokens",
          render: ([, r]) => number(rollout ? r.tokens_per_accepted : r.tokens),
        },
        { label: "Retries", render: ([, r]) => number(r.retries) },
      ]}
    />
  );
}
