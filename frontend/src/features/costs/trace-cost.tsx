import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { workspaceId } from "@/lib/navigation";
import {
  getGetWorkspaceChargesQueryOptions,
  getGetAccountChargesQueryOptions,
  type CallCost,
} from "@/lib/api/generated";
import { Disclosure } from "@/ui/molecules/disclosure";
import { Link } from "@/ui/atoms";
import { poll } from "@/lib/api/polling";
import { label } from "@/features/monitoring/format";
import { type Filters, costLink, defaultRange, usd } from "./shared";

function Charge({ entry }: Readonly<{ entry: CallCost }>) {
  return (
    <li>
      <strong>{entry.model}</strong>
      {" · "}
      <span>
        {label(entry.state)}
        {entry.usd != null && " · " + usd(entry.usd)}
      </span>
      {entry.reason && <p className="monitor-help">{entry.reason}</p>}
      {entry.lines.length > 0 && (
        <ul>
          {entry.lines.map((line) => (
            <li
              key={[line.item, line.quantity, line.rate, line.source].join("-")}
            >
              <span>
                {label(line.item)} · {usd(line.usd)}
              </span>{" "}
              <small>
                {line.quantity} {line.unit} · {line.source}
              </small>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}
function TraceCharges({ trace }: Readonly<{ trace: string }>) {
  const filters: Filters = {
    period: "custom",
    ...defaultRange(),
    trace_id: trace,
  };
  const options = workspaceId()
    ? getGetWorkspaceChargesQueryOptions(filters)
    : getGetAccountChargesQueryOptions(filters);
  const q = useQuery({ ...options, ...poll(15000) });
  if (q.isPending) return <output>Loading charges…</output>;
  if (q.isError) return <p role="alert">Couldn’t load charges.</p>;
  if (!q.data.items.length)
    return <p>No charge records available for this trace.</p>;
  return (
    <>
      <ol className="trace-charges">
        {q.data.items.map((entry) => (
          <Charge key={entry.id} entry={entry} />
        ))}
      </ol>
      <Link href={costLink(filters, "calls")}>
        {q.data.more ? "View all charges" : "View charge details"}
      </Link>
    </>
  );
}
export function TraceCost({ trace }: Readonly<{ trace: string }>) {
  const [open, setOpen] = useState(false);
  return (
    <Disclosure
      summary="Cost breakdown"
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      {open && <TraceCharges trace={trace} />}
    </Disclosure>
  );
}
