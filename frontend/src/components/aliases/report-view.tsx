"use client";

import { requestLink } from "@/components/monitoring/links";
import { useState } from "react";
import { poll } from "@/lib/api/polling";
import { Label, Link } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { useGetAliasReport } from "@/lib/api/generated";
import type { Context } from "@/components/workspace/context";
import { MetricsView } from "./metrics-view";
import { History } from "./history";

export function ReportView({
  ctx,
  name,
  history,
}: Readonly<{
  ctx: Context;
  name: string;
  history: boolean;
}>) {
  const [days, setDays] = useState(7);
  const { data, isError } = useGetAliasReport(
    name,
    { days },
    { query: poll(30_000) },
  );
  const renderReport = () => {
    if (isError) return <p role="alert">Could not load this report.</p>;
    if (data)
      return history ? (
        <History ctx={ctx} name={name} versions={data.versions} />
      ) : (
        <MetricsView data={data} />
      );
    return <p>Loading report…</p>;
  };
  function reportPeriod() {
    if (days === 1) return "24h";
    return days === 7 ? "7d" : "30d";
  }
  return (
    <section className="panel">
      <div className="record-head">
        <h2>{history ? "Policy versions" : "Alias activity"}</h2>
        <div className="actions">
          <Link
            href={requestLink({
              target: name,
              period: reportPeriod(),
            })}
          >
            View requests
          </Link>
          {!history && (
            <Label>
              <Select
                aria-label="Activity period"
                value={days}
                onChange={(e) => setDays(Number(e.target.value))}
              >
                <option value={1}>24 hours</option>
                <option value={7}>7 days</option>
                <option value={30}>30 days</option>
              </Select>
            </Label>
          )}
        </div>
      </div>
      {renderReport()}
    </section>
  );
}
