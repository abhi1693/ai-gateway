import { UsageChart } from "@/ui/organisms/usage-chart";
import { usd } from "@/features/costs/spend";
import { compact } from "@/features/account/activity/metrics-config";
import { breakdownRows, metrics, type Metric, type Filters } from "./analysis";
import type { UsageReport } from "@/lib/api/generated";

export function PeriodChart({
  data,
  filters,
  metric,
}: Readonly<{ data: UsageReport; filters: Filters; metric: Metric }>) {
  const dates = new Set<string>();
  const groups = new Map<string, Map<string, number | null>>();
  for (const cell of breakdownRows(data, filters)) {
    const byRow = filters.rows === "period";
    const day = byRow ? cell.label : cell.column;
    if (!day) continue;
    const key = (byRow ? cell.column : cell.label) ?? metrics[metric];
    const series = groups.get(key) ?? new Map<string, number | null>();
    dates.add(day);
    series.set(day, cell[metric] === null ? null : Number(cell[metric]));
    groups.set(key, series);
  }
  const days = [...dates].sort();
  const series = [...groups].map(([label, values]) => ({
    label,
    values: days.map((day) => values.get(day) ?? null),
  }));
  if (series.length > 9)
    return (
      <p>
        Filter to nine groups or fewer to compare periods in a chart, or use the
        table for all groups.
      </p>
    );
  return (
    <UsageChart
      name="Usage over time"
      labels={days.map((d) => d.slice(5))}
      fullLabels={days.map((day) => day + " UTC")}
      starts={days.map((d) => Date.parse(d) / 1000)}
      series={series}
      monetary={metric === "cost"}
      format={metric === "cost" ? usd : compact}
    />
  );
}
