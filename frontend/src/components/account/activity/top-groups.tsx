"use client";

import { workspaceName } from "@/components/monitoring/report";
import { Link } from "@/ui/atoms";
import { seriesColor } from "@/ui/organisms/usage-chart";
import { workspaceHref } from "@/lib/navigation";
import type { ActivityGroup } from "@/lib/api/generated";
import { requestLink } from "@/components/monitoring/links";
import { number, usd } from "@/components/monitoring/format";
import {
  type Measure,
  type Filters,
  type Scope,
  format,
  summaryUrl,
  available,
} from "./metrics-config";

export function TopGroups({
  rows,
  metric,
  kind,
  scope,
  ctx,
}: Readonly<{
  rows: ActivityGroup[];
  metric: Measure;
  kind: "model" | "token" | "workspace";
  scope: Filters;
  ctx: Scope;
}>) {
  const ranked = rows
    .map((r, color) => ({ r, color }))
    .filter(({ r }) => r.id != null && available(r, metric));
  const top = ranked[0]?.r[metric] || 1;
  const filterKey = kind === "token" ? "token_id" : "model";
  function emptyMessage() {
    if (metric === "estimated_usd") return "No spend recorded";
    return metric === "tokens"
      ? "No token counts reported"
      : "No requests recorded";
  }
  return (
    <ol className="usage-rank">
      {ranked.slice(0, 5).map(({ r, color }) => {
        const destination =
          kind === "workspace" && r.id
            ? workspaceHref(
                r.id,
                summaryUrl("/overview", {
                  period: scope.period,
                  mode: scope.mode,
                  measure: metric,
                }),
              )
            : requestLink({
                ...scope,
                [filterKey]: r.id,
              });
        return (
          <li key={r.id ?? "others"}>
            <div>
              <span>
                {r.id ? <Link href={destination}>{r.name}</Link> : r.name}
                {kind === "token" && !("owner" in ctx.data) && (
                  <small>{workspaceName(ctx.account, r.workspace_id)}</small>
                )}
              </span>
              <strong
                title={
                  metric === "estimated_usd"
                    ? usd(r[metric])
                    : number(r[metric])
                }
              >
                {format(metric, r[metric])}
              </strong>
            </div>
            <div className="rank-meter">
              <span
                style={{
                  width: ((r[metric] ?? 0) / top) * 100 + "%",
                  background: seriesColor(color),
                }}
              />
            </div>
          </li>
        );
      })}
      {!ranked.length && <li>{emptyMessage()}</li>}
    </ol>
  );
}
