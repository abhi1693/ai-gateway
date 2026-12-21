import { poll, reportInterval } from "@/lib/api/polling";
import { useQuery } from "@tanstack/react-query";
import {
  getGetAccountActivityQueryOptions,
  getGetWorkspaceActivityQueryOptions,
  type GetAccountActivityParams as Filters,
  type ActivityReport,
  type AccountInfo,
} from "@/lib/api/generated";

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
