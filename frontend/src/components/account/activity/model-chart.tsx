"use client";

import { controlsFor } from "@/components/monitoring/report";
import { ChevronRight } from "lucide-react";
import { Icon, Link } from "@/ui/atoms";
import { UsageChart } from "@/ui/organisms/usage-chart";
import type { ActivityReport } from "@/lib/api/generated";
import {
  measures,
  type Measure,
  type Filters,
  type Scope,
  format,
  available,
} from "./metrics-config";
import { Coverage } from "./coverage";
import { TopGroups } from "./top-groups";

export function ModelChart({
  data,
  metric,
  filters,
  profile,
  ctx,
}: Readonly<{
  data: ActivityReport;
  metric: Measure;
  filters: Filters;
  profile: boolean;
  ctx: Scope;
}>) {
  const chartName = measures[metric] + " by model";
  const groups = data.models
    .map((model, color) => ({ model, color }))
    .filter(({ model }) => available(model, metric));
  const long = filters.period === "7d" || filters.period === "30d";
  return (
    <div className="usage-chart-layout">
      <div>
        <div className="usage-heading">
          {profile ? (
            <strong className="usage-total">
              {format(
                metric,
                available(data.current, metric) ? data.current[metric] : null,
              )}
            </strong>
          ) : (
            <h2>{chartName}</h2>
          )}
          <small>
            {long
              ? "Daily · UTC"
              : filters.period === "1h"
                ? "Every 5 minutes"
                : "Hourly"}
          </small>
        </div>
        {!groups.length ? (
          <div className="chart-empty">
            {metric === "estimated_usd"
              ? "No price estimates are available for these calls."
              : metric === "tokens"
                ? "No token counts were reported."
                : "No model calls recorded."}
          </div>
        ) : (
          <UsageChart
            name={chartName}
            {...controlsFor(data, filters)}
            series={groups.map(({ model, color }) => ({
              label: model.name,
              values: model.trend.map((p) => p[metric]),
              color,
            }))}
            format={(n) => format(metric, n)}
            monetary={metric === "estimated_usd"}
            showLegend={groups.length > 5}
          />
        )}
        <Coverage usage={data.current} metric={metric} />
      </div>
      <div className="top-models">
        <h2>
          Top models <small>by {measures[metric].toLowerCase()}</small>
        </h2>
        <TopGroups
          ctx={ctx}
          rows={data.models}
          metric={metric}
          kind="model"
          scope={filters}
        />
        {!profile && data.model_totals.length > 0 && (
          <Link className="model-breakdown-link" href="#model-activity">
            View all model activity ({data.model_totals.length})
            <Icon icon={ChevronRight} />
          </Link>
        )}
      </div>
    </div>
  );
}
