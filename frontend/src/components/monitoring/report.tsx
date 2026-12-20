"use client";
import { poll, reportInterval } from "@/lib/api/polling";
import { useQuery } from "@tanstack/react-query";
import { Select } from "@/ui/atoms";
import {
  getGetAccountActivityQueryOptions,
  getGetWorkspaceActivityQueryOptions,
  type GetAccountActivityParams as Filters,
  type ActivityReport,
  type AccountInfo,
} from "@/lib/api/generated";
import { periods } from "./links";
export const price = (v: number) =>
  v === 0
    ? "$0"
    : v.toLocaleString("en-US", {
        style: "currency",
        currency: "USD",
        minimumFractionDigits: 2,
        maximumFractionDigits: v >= 1 ? 2 : v >= 0.01 ? 4 : 8,
      });
export const workspaceName = (account: AccountInfo, id: string | null) =>
  account.workspaces.find((w) => w.id === id)?.name ?? "Unavailable";

export function controlsFor(data: ActivityReport, filters: Filters) {
  const long = filters.period === "7d" || filters.period === "30d";
  const ticks = data.trend.map(
    (p) => new Date(Math.max(p.start, data.start) * 1000),
  );
  return {
    labels: ticks.map((d) =>
      d.toLocaleString(
        undefined,
        long
          ? { month: "short", day: "numeric", timeZone: "UTC" }
          : { hour: "2-digit", minute: "2-digit" },
      ),
    ),
    fullLabels: ticks.map(
      (d) =>
        d.toLocaleString(undefined, {
          dateStyle: "medium",
          timeStyle: "short",
          ...(long ? { timeZone: "UTC" } : {}),
        }) + (long ? " UTC" : ""),
    ),
  };
}

export function useActivity(
  scoped: boolean,
  { workspace_id, period, mode, measure }: Filters,
  enabled = true,
) {
  const options = scoped
    ? getGetWorkspaceActivityQueryOptions({ period, mode, measure })
    : getGetAccountActivityQueryOptions({
        workspace_id,
        period,
        mode,
        measure,
      });
  return useQuery({ ...options, ...poll(reportInterval(period)), enabled });
}
export function ReportFilters({
  filters,
  update,
  workspaces,
  profile = false,
}: {
  filters: Filters;
  update: (value: Filters) => void;
  workspaces?: AccountInfo["workspaces"];
  profile?: boolean;
}) {
  return (
    <div className="report-filters">
      {!profile && workspaces && (
        <Select
          aria-label="Workspace"
          value={filters.workspace_id ?? ""}
          onChange={(e) =>
            update({ workspace_id: e.target.value || undefined })
          }
        >
          <option value="">All workspaces</option>
          {workspaces.map((w) => (
            <option key={w.id} value={w.id}>
              {w.name}
            </option>
          ))}
        </Select>
      )}
      <Select
        aria-label="Period"
        value={filters.period}
        onChange={(e) =>
          update({ period: e.target.value as Filters["period"] })
        }
      >
        {Object.entries(periods).map(([k, label]) => (
          <option key={k} value={k}>
            {label}
          </option>
        ))}
      </Select>
    </div>
  );
}
