"use client";

import { useGetChargeHistory, type CallCost } from "@/lib/api/generated";
import { date, label } from "@/components/monitoring/format";
import { usd } from "./shared";
import { Warning } from "./warning";

export function Adjustments({ entry }: Readonly<{ entry: CallCost }>) {
  const history = useGetChargeHistory(entry.id);
  return (
    <div>
      <h3>Corrections</h3>
      <Warning error={history.error} />
      {history.data?.map((change) => (
        <p key={change.revision}>
          {date(change.created)} · {label(change.reason)} ·{" "}
          {usd(change.previous)} → {usd(change.updated)}
        </p>
      ))}
    </div>
  );
}
