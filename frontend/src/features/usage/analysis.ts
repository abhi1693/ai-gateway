import type {
  GetWorkspaceUsageReportParams,
  GetWorkspaceUsageReportRows,
  UsageCell,
  UsageReport,
} from "@/lib/api/generated";
import { usd } from "@/features/costs/spend";
import { number } from "@/features/monitoring/format";

export type Filters = GetWorkspaceUsageReportParams;
export type Axis = GetWorkspaceUsageReportRows;
export const dimensions = {
  model: "Model",
  provider: "Provider",
  project: "Project",
  token: "API token",
  alias: "Alias",
  operation: "Operation",
  source: "Source",
};
export const axes: Record<Axis, string> = { ...dimensions, period: "Period" };
export const metrics = {
  tokens: "Tokens",
  cost: "Costs",
  requests: "Requests",
};
export type Metric = keyof typeof metrics;
export function display(row: UsageCell, metric: Metric) {
  return metric === "cost" ? usd(row.cost) : number(row[metric]);
}
export function axisName(data: UsageReport, axis: Axis, value: string | null) {
  if (value == null)
    return "Unattributed (no " + axes[axis].toLowerCase() + ")";
  if (axis === "token" && data.token_names[value])
    return data.token_names[value] + " · " + value.slice(-6);
  if (axis === "project" && value === "_personal") return "Personal (default)";
  return value;
}

export function breakdownRows(data: UsageReport, f: Filters) {
  const rows = f.rows ?? "model";
  // Preserve distinct groups even when two token names and short IDs match.
  const labels = new Map<string, string>();
  const used = new Set<string>();
  function name(axis: Axis, value: string | null) {
    const key = JSON.stringify([axis, value]);
    const existing = labels.get(key);
    if (existing !== undefined) return existing;
    const base = axisName(data, axis, value);
    let text = base;
    for (let n = 2; used.has(axis + ":" + text); n++)
      text = base + " (" + n + ")";
    labels.set(key, text);
    used.add(axis + ":" + text);
    return text;
  }
  return data.cells.map((cell) => ({
    ...cell,
    label: name(rows, cell.label),
    column: f.columns ? name(f.columns, cell.column) : null,
  }));
}

function csvField(value: string | null) {
  if (value === null) return "";
  const safe = /^[=+@-]/.test(value.trimStart()) ? "'" + value : value;
  return '"' + safe.replaceAll('"', '""') + '"';
}

export function download(data: UsageReport, f: Filters) {
  const headings = [
    axes[f.rows ?? "model"],
    ...(f.columns ? [axes[f.columns]] : []),
    "Requests",
    "Calls",
    "Tokens",
    "Input tokens",
    "Output tokens",
    "Cached input",
    "Cache reads",
    "Known USD",
    "Cache savings USD",
    "Unpriced calls",
    "Missing token counts",
  ];
  const rows = breakdownRows(data, f).map((r) => [
    csvField(r.label),
    ...(f.columns ? [csvField(r.column)] : []),
    r.requests,
    r.calls,
    r.tokens,
    r.input_tokens,
    r.output_tokens,
    r.cached,
    r.hits,
    r.cost,
    r.saved,
    r.unpriced,
    r.missing_tokens,
  ]);
  const csv = [headings, ...rows].map((row) => row.join(",")).join("\r\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([csv], { type: "text/csv;charset=utf-8" }),
  );
  a.download = "workspace-usage.csv";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}
