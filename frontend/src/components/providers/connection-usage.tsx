"use client";
import { ErrorToast } from "@/ui/organisms/notifications";

import { poll } from "@/lib/api/polling";
import { Activity } from "lucide-react";
import { Link } from "@/ui/atoms";
import { DetailSection } from "@/ui/organisms/detail";
import { requestLink } from "@/components/monitoring/links";
import { useGetProviderUsage } from "@/lib/api/generated";
import { date } from "@/ui/date";
import { AccountLimits } from "./account-limits";
import { Table } from "@/ui/organisms/table";

export function ConnectionUsage({ name }: Readonly<{ name: string }>) {
  const { data, isError } = useGetProviderUsage(name, { query: poll(60_000) });
  return (
    <>
      {data && (
        <AccountLimits quota={data.quota} subscription={data.subscription} />
      )}
      <DetailSection
        title="Workspace usage"
        icon={Activity}
        action={
          <Link href={requestLink({ connection: name })}>View requests</Link>
        }
      >
        {isError && (
          <ErrorToast
            message={
              data
                ? "Usage is temporarily unavailable. Showing the last report."
                : "Usage is temporarily unavailable."
            }
          />
        )}
        {!data && !isError && (
          <output className="status-small">Loading usage…</output>
        )}
        {data && (
          <>
            <Table
              label="Requests through this gateway"
              compact
              empty="No recorded requests"
              rows={[
                { period: "Today", totals: data.day },
                { period: "This month", totals: data.month },
              ]}
              columns={[
                { label: "Period (UTC)", value: (row) => row.period },
                {
                  label: "Requests",
                  value: (row) => row.totals.requests ?? "",
                  render: ({ totals }) =>
                    totals.requests?.toLocaleString() ?? "Unknown",
                },
                {
                  label: "Reported tokens",
                  value: (row) => row.totals.tokens ?? "",
                  render: ({ totals }) => (
                    <>
                      {totals.tokens?.toLocaleString() ?? "Unknown"}
                      {!!totals.unreported && (
                        <small>
                          {totals.unreported.toLocaleString()} requests missing
                          token counts
                        </small>
                      )}
                    </>
                  ),
                },
              ]}
            />
            <small className="detail-updated">
              {data.last_used
                ? "Last used " + date(data.last_used)
                : "No recorded requests"}
            </small>
          </>
        )}
      </DetailSection>
    </>
  );
}
