"use client";

import { Link } from "@/ui/atoms";
import { Table } from "@/ui/organisms/table";
import type { ActivityReport } from "@/lib/api/generated";
import { requestLink } from "@/components/monitoring/links";
import { number } from "@/components/monitoring/format";
import { type Filters, format } from "./metrics-config";

export function ModelBreakdown({
  data,
  filters,
}: Readonly<{
  data: ActivityReport;
  filters: Filters;
}>) {
  if (!data.model_totals.length) return null;
  return (
    <section className="account-panel model-breakdown" id="model-activity">
      <h2>
        Model activity <small>({data.model_totals.length})</small>
      </h2>
      <Table
        label="model activity"
        rows={data.model_totals}
        rowId={(m) => m.name}
        empty="No matching models."
        columns={[
          {
            label: "Model",
            value: (m) => m.name,
            render: (m) => (
              <Link href={requestLink({ ...filters, model: m.name })}>
                {m.name}
              </Link>
            ),
          },
          { label: "Requests", value: (m) => m.requests },
          { label: "Completed", value: (m) => m.completed },
          { label: "Provider calls", value: (m) => m.calls },
          {
            label: "Tokens",
            value: (m) => (m.reported ? m.tokens : -1),
            render: (m) =>
              m.reported ? (
                <>
                  {number(m.tokens)}
                  {m.reported < m.calls && (
                    <small>
                      {number(m.reported)} of {number(m.calls)} calls reported
                    </small>
                  )}
                </>
              ) : (
                "Not reported"
              ),
          },
          {
            label: "Known API spend",
            value: (m) => m.estimated_usd ?? -1,
            render: (m) => format("estimated_usd", m.estimated_usd),
          },
        ]}
      />
    </section>
  );
}
