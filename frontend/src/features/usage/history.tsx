import { Button, Link } from "@/ui/atoms";
import { Table, type Column } from "@/ui/organisms/table";
import { Pager } from "@/ui/organisms/pager";
import { traceLink } from "@/features/monitoring/links";
import { date, number } from "@/features/monitoring/format";
import { usd } from "@/features/costs/spend";
import type { UsageReport, UsageCell } from "@/lib/api/generated";
import type { Filters } from "./analysis";

const counts: Column<UsageCell>[] = [
  { label: "Calls", value: (r) => r.calls },
  {
    label: "Input",
    value: (r) => r.input_tokens ?? -1,
    render: (r) => number(r.input_tokens),
  },
  {
    label: "Cached",
    value: (r) => r.cached ?? -1,
    render: (r) => number(r.cached),
  },
  {
    label: "Output",
    value: (r) => r.output_tokens ?? -1,
    render: (r) => number(r.output_tokens),
  },
  {
    label: "Total tokens",
    value: (r) => r.tokens ?? -1,
    render: (r) => number(r.tokens),
  },
  {
    label: "Known spend",
    value: (r) => Number(r.cost ?? -1),
    render: (r) => usd(r.cost),
  },
];
export function History({
  data,
  filters,
  update,
}: Readonly<{
  data: UsageReport;
  filters: Filters;
  update: (f: Filters) => void;
}>) {
  return (
    <>
      {data.users.length > 0 && (
        <section className="account-panel usage-panel">
          <h2>Cost per active Playground user</h2>
          <small>
            Monthly totals within the selected window for users with attributed
            chats. Median and P90 include only users with fully priced API
            spend.
          </small>
          <Table
            compact
            label="Monthly user spend"
            rows={data.users}
            empty="No active users"
            columns={[
              { label: "Month (UTC)", value: (r) => r.month },
              { label: "Active users", value: (r) => r.active },
              { label: "Fully priced", value: (r) => r.priced },
              { label: "Median", render: (r) => usd(r.median) },
              { label: "P90", render: (r) => usd(r.p90) },
            ]}
          />
        </section>
      )}
      {data.chats.length > 0 && (
        <section className="account-panel usage-panel">
          <h2>Recent Playground chats</h2>
          <small>
            Select a chat to filter the report. Showing up to 20 recent chats.
          </small>
          <Table
            label="Recent chats"
            rows={data.chats}
            empty="No chats"
            columns={[
              {
                label: "Chat ID",
                value: (r) => r.label ?? "",
                render: (r) => (
                  <Button
                    variant="quiet"
                    onClick={() => update({ chat_id: r.label })}
                  >
                    {r.label}
                  </Button>
                ),
              },
              { label: "Requests", value: (r) => r.requests },
              ...counts,
            ]}
          />
        </section>
      )}
      <section className="account-panel usage-panel">
        <h2>Request history</h2>
        <Table
          label="Request history"
          rows={data.recent}
          empty="No requests on this page"
          pager={
            <Pager
              pageIndex={(filters.page ?? 1) - 1}
              setPage={(index) => update({ page: index + 1 })}
              hasNext={data.more}
            />
          }
          columns={[
            {
              label: "Latest call",
              render: (r) =>
                r.label && (
                  <Link
                    href={traceLink(r.label, {
                      period: filters.period,
                      mode: filters.mode,
                    })}
                  >
                    {date(r.latest ?? 0)}
                  </Link>
                ),
            },
            { label: "Models", value: (r) => r.column ?? "—" },
            ...counts,
          ]}
        />
      </section>
    </>
  );
}
