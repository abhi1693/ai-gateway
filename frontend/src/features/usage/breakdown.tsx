import { PeriodChart } from "./period-chart";
import { Download } from "lucide-react";
import { Button, Icon } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Field } from "@/ui/molecules/fields";
import { Segments } from "@/ui/molecules/segments";
import { Table, type Column } from "@/ui/organisms/table";
import type { UsageReport, UsageCell } from "@/lib/api/generated";
import {
  display,
  axes,
  metrics,
  breakdownRows,
  download,
  type Metric,
  type Filters,
  type Axis,
} from "./analysis";
import { Rankings } from "./rankings";

const intervals = ["day", "week", "month"] as const;
function Matrix({
  data,
  filters,
  metric,
}: Readonly<{ data: UsageReport; filters: Filters; metric: Metric }>) {
  const rows = breakdownRows(data, filters);
  const labels = [...new Set(rows.map((r) => r.column))].sort();
  const heading = axes[filters.rows ?? "model"];
  const groups = new Map<string, Map<string | null, UsageCell>>();
  for (const row of rows) {
    const cells = groups.get(row.label) ?? new Map<string | null, UsageCell>();
    cells.set(row.column, row);
    groups.set(row.label, cells);
  }
  // Wide dimensions use a long table so every value remains reachable.
  if (labels.length > 12 && filters.columns)
    return (
      <Table
        label="Usage breakdown"
        empty="No matching entries"
        rows={rows}
        columns={[
          { label: heading, value: (r) => r.label },
          { label: axes[filters.columns], value: (r) => r.column ?? "" },
          {
            label: metrics[metric],
            value: (r) => Number(r[metric] ?? -1),
            render: (r) => display(r, metric),
          },
        ]}
      />
    );
  const columns: Column<{ name: string }>[] = [
    { label: heading, value: (r) => r.name },
    ...labels.map((label) => ({
      label:
        label === null
          ? metrics[metric]
          : axes[filters.columns ?? "model"] + " · " + label,
      value: ({ name }: { name: string }) =>
        Number(groups.get(name)?.get(label)?.[metric] ?? -1),
      render: ({ name }: { name: string }) => {
        const cell = groups.get(name)?.get(label);
        return cell ? display(cell, metric) : "—";
      },
    })),
  ];
  return (
    <Table
      key={JSON.stringify([heading, labels, metric])}
      label="Usage breakdown"
      empty="No matching entries"
      rows={Array.from(groups.keys(), (name) => ({ name }))}
      columns={columns}
    />
  );
}

export function Breakdown({
  data,
  filters,
  update,
  metric,
  table,
  setTable,
}: Readonly<{
  data: UsageReport;
  filters: Filters;
  update: (f: Filters) => void;
  metric: Metric;
  table: boolean;
  setTable: (b: boolean) => void;
}>) {
  const row = filters.rows ?? "model";
  function axis(field: "rows" | "columns", label: string) {
    return (
      <Field label={label}>
        {(props) => (
          <Select
            {...props}
            value={field === "rows" ? row : (filters.columns ?? "")}
            onChange={(e) => {
              const choice = Object.keys(axes).find(
                (k): k is Axis => k === e.target.value,
              );
              if (field === "columns") update({ columns: choice });
              else
                update({
                  rows: choice,
                  columns:
                    choice === filters.columns ? undefined : filters.columns,
                });
            }}
          >
            {field === "columns" && <option value="">None</option>}
            {Object.entries(axes).map(([key, name]) => (
              <option
                key={key}
                value={key}
                disabled={field === "columns" && key === row}
              >
                {name}
              </option>
            ))}
          </Select>
        )}
      </Field>
    );
  }
  function results() {
    if (table) return <Matrix data={data} filters={filters} metric={metric} />;
    if (row === "period" || filters.columns === "period")
      return <PeriodChart data={data} filters={filters} metric={metric} />;
    return (
      <Rankings
        rows={breakdownRows(data, filters)}
        metric={metric}
        limit={12}
      />
    );
  }
  return (
    <section className="account-panel usage-panel">
      <div className="usage-heading">
        <h2>Breakdown</h2>
        <div className="report-filters">
          <Segments
            label="Breakdown view"
            options={{ chart: "Chart", table: "Table" }}
            selected={table ? "table" : "chart"}
            onChange={(v) => setTable(v === "table")}
          />
          <Button
            disabled={data.truncated}
            onClick={() => download(data, filters)}
          >
            <Icon icon={Download} />
            Export CSV
          </Button>
        </div>
      </div>
      <div className="usage-fields">
        {axis("rows", "Rows")}
        {axis("columns", "Columns")}
        {(row === "period" || filters.columns === "period") && (
          <Field label="Interval (UTC)">
            {(props) => (
              <Select
                {...props}
                value={filters.interval ?? "day"}
                onChange={(e) =>
                  update({
                    interval: intervals.find((i) => i === e.target.value),
                  })
                }
              >
                <option value="day">Daily</option>
                <option value="week">Weekly</option>
                <option value="month">Monthly</option>
              </Select>
            )}
          </Field>
        )}
      </div>
      {results()}
      <small>
        Requests can appear in multiple groups when a retry or routing decision
        uses another model. CSV includes every metric for the selected grouping.
      </small>
    </section>
  );
}
