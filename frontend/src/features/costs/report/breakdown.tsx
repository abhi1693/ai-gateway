"use client";

import { Button } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Table } from "@/ui/organisms/table";
import { UsageChart } from "@/ui/organisms/usage-chart";
import type { CostReport, SpendingGroup } from "@/lib/api/generated";
import {
  usd,
  calendar,
  known,
  dimensions,
  fieldFor,
  type Group,
  type Filters,
} from "@/features/costs/shared";
import type { Update } from "./filters";
import { Efficiency } from "./efficiency";

export function Breakdown({
  data,
  f,
  update,
  scoped,
}: Readonly<{
  data: CostReport;
  f: Filters;
  update: Update;
  scoped: boolean;
}>) {
  const group = f.group ?? "provider";
  const title = dimensions[group];
  const total = Number(data.current.known);
  const range = (r: SpendingGroup) =>
    r.previous ? Number(r.current.known) - Number(r.previous.known) : null;
  const selectedArchive =
    !!f.workspace_id && !!data.retained_workspaces?.[f.workspace_id];
  function drill(r: SpendingGroup) {
    if (group === "workspace" && data.retained_workspaces?.[r.id]) {
      update({ workspace_id: r.id, group: "provider" }, "summary");
    } else {
      update(
        { [fieldFor(group)]: r.id },
        selectedArchive ? "summary" : "calls",
      );
    }
  }
  return (
    <>
      {data.current.calls > 0 && (
        <section className="account-panel cost-daily">
          <div className="cost-heading">
            <h2>Daily API spend</h2>
            <small>USD · UTC</small>
          </div>
          {total > 0 ? (
            <UsageChart
              name="Daily API spend"
              monetary
              starts={data.days.map((day) => day.start)}
              labels={data.days.map((d) =>
                new Date(d.start * 1000).toLocaleDateString(undefined, {
                  month: "short",
                  day: "numeric",
                  timeZone: "UTC",
                }),
              )}
              fullLabels={data.days.map(
                (d) =>
                  calendar(d.start) +
                  " UTC · " +
                  d.calls +
                  " calls · " +
                  d.unresolved +
                  " unresolved",
              )}
              series={[
                {
                  label: "Reported",
                  values: data.days.map((row) => Number(row.reported)),
                },
                {
                  label: "Estimated",
                  values: data.days.map((row) => Number(row.estimated)),
                },
              ]}
              format={usd}
            />
          ) : (
            <p>
              {data.current.unresolved
                ? "No positive charges could be confirmed. Review unresolved calls for missing prices or usage."
                : "No metered spend in this period."}
            </p>
          )}
        </section>
      )}
      <section className="account-panel">
        <div className="cost-heading">
          <h2>Spend by {title.toLowerCase()}</h2>
          <Select
            aria-label="Group costs by"
            value={group}
            onChange={(e) => update({ group: e.target.value as Group })}
          >
            {Object.entries(dimensions)
              .filter(([key]) => !scoped || key !== "workspace")
              .map(([key, text]) => (
                <option key={key} value={key}>
                  {text}
                </option>
              ))}
          </Select>
        </div>
        <Table<SpendingGroup>
          label="spending groups"
          rows={data.groups}
          rowId={(r) => r.id}
          compact
          columns={[
            {
              label: title,
              value: (r) => r.name,
              render: (r) => (
                <>
                  <Button
                    variant="quiet"
                    className="cost-action"
                    onClick={() => drill(r)}
                  >
                    {r.name}
                  </Button>
                  {["connection", "token"].includes(group) &&
                    r.name !== r.id && <small>{r.id.slice(0, 8)}</small>}
                </>
              ),
            },
            { label: "Calls", value: (r) => r.current.calls },
            {
              label: "Priced / API",
              value: (r) => r.current.priced,
              render: (r) =>
                r.current.metered
                  ? r.current.priced + " / " + r.current.metered
                  : "—",
            },
            {
              label: "Reported",
              value: (r) => Number(r.current.reported),
              render: (r) =>
                r.current.metered ? usd(r.current.reported) : "—",
            },
            {
              label: "Estimated",
              value: (r) => Number(r.current.estimated),
              render: (r) =>
                r.current.metered ? usd(r.current.estimated) : "—",
            },
            { label: "Unresolved", value: (r) => r.current.unresolved },
            {
              label: "Known spend",
              value: (r) => Number(r.current.known),
              render: (r) => <b>{known(r.current)}</b>,
            },
            {
              label: "Share",
              value: (r) => Number(r.current.known),
              render: (r) =>
                total
                  ? ((100 * Number(r.current.known)) / total).toFixed(1) + "%"
                  : "—",
            },
            {
              label: "Change",
              value: (r) => range(r) ?? 0,
              render: (r) => (range(r) == null ? "—" : usd(range(r))),
            },
          ]}
          empty="No provider calls match this period and filters."
        />
        <small>
          Change compares known spend with the preceding equal time span. Select
          a row to filter the report.
        </small>
      </section>
      <Efficiency s={data.current} />
    </>
  );
}
