"use client";

import dynamic from "next/dynamic";
import { CostView } from "@/features/costs/report/cost-view";
import { params as costParams } from "@/features/costs/shared";
import { useState } from "react";
import { useActivity, controlsFor } from "@/features/monitoring/report";
import { ReportFilters } from "@/features/monitoring/report-filters";
import { ArrowRight, ChevronRight } from "lucide-react";
import type { Context } from "@/features/workspace/context";
import { Button, Icon, Link } from "@/ui/atoms";
import { UsageChart } from "@/ui/organisms/usage-chart";
import type {
  ActivityReport,
  GetAccountActivityPeriod,
} from "@/lib/api/generated";
import {
  periods,
  requestLink,
  tracePattern,
} from "@/features/monitoring/links";
import { Problem } from "@/features/monitoring/problem";
import { Updated } from "@/features/monitoring/updated";
import {
  measures,
  type Measure,
  type Filters,
  type Scope,
  compact,
  summaryUrl,
} from "./metrics-config";
import { Segments } from "@/ui/molecules/segments";
import { TopGroups } from "./top-groups";
import { ModelChart } from "./model-chart";
import { ModelBreakdown } from "./model-breakdown";
import { Metrics } from "./metrics";
import { Trends } from "./trends";

const Dashboard = dynamic(
  () => import("@/features/usage/dashboard").then((module) => module.Dashboard),
  { loading: () => <p role="status">Loading usage…</p> },
);

function initialFilters(ctx: Scope, profile: boolean): Filters {
  const search = new URLSearchParams(location.search);
  const period = search.get("period") as GetAccountActivityPeriod;
  const id = search.get("workspace_id");
  function selectedPeriod() {
    if (Object.hasOwn(periods, period)) return period;
    return profile ? "7d" : "24h";
  }
  return {
    period: selectedPeriod(),
    mode:
      !profile && search.get("mode") === "evaluation" ? "evaluation" : "live",
    ...(!profile && !("owner" in ctx.data) && id && tracePattern.test(id)
      ? { workspace_id: id }
      : {}),
  };
}

const accountViews = { summary: "Overview", trends: "Trends", costs: "Costs" };

const workspaceViews = {
  summary: "Summary",
  usage: "Usage",
  trends: "Trends",
  costs: "Costs",
};

function isWorkspace(ctx: Scope): ctx is Context {
  return "owner" in ctx.data;
}

export function Report({
  ctx,
  profile = false,
}: Readonly<{
  ctx: Scope;
  profile?: boolean;
}>) {
  const [filters, setFilters] = useState(() => initialFilters(ctx, profile));
  const [metric, setMetric] = useState<Measure>(() => {
    const measure = new URLSearchParams(location.search).get(
      "measure",
    ) as Measure;
    return Object.hasOwn(measures, measure) ? measure : "tokens";
  });
  const scoped = isWorkspace(ctx);
  // Billing contacts can read costs, not request activity.
  const costsOnly = ctx.account.account.role === "billing";
  const allViews = scoped ? workspaceViews : accountViews;
  const views = costsOnly ? { costs: allViews.costs } : allViews;
  const [view, setView] = useState(() => {
    const key = new URLSearchParams(location.search).get("view");
    if (costsOnly) return "costs";
    return !profile && key && Object.hasOwn(views, key) ? key : "summary";
  });
  const query = useActivity(
    scoped,
    { ...filters, measure: metric },
    view !== "costs" && view !== "usage",
  );
  const data = query.data;
  function update(patch: Filters, measure = metric, nextView = view) {
    setView(nextView);
    const next = { ...filters, ...patch };
    setFilters(next);
    const traffic = next.mode === "evaluation" ? "evaluation" : undefined;
    history.replaceState(
      null,
      "",
      nextView === "costs"
        ? location.pathname +
            costParams({
              workspace_id: next.workspace_id,
              traffic,
            })
        : summaryUrl(location.pathname, { ...next, measure }, nextView),
    );
  }
  const navigation = (
    <Segments
      variant="tabs"
      label={scoped ? "Overview views" : "Activity views"}
      options={views}
      selected={view}
      onChange={(key) => {
        if (key !== view) update({}, metric, key);
      }}
    />
  );
  if (view === "usage" && scoped)
    return (
      <div className="usage-report">
        {navigation}
        <Dashboard
          key={ctx.data.owner}
          period={filters.period}
          mode={filters.mode}
          change={(patch) => update(patch)}
        />
      </div>
    );
  if (view === "costs")
    return (
      <div className="usage-report">
        {navigation}
        <CostView
          ctx={ctx}
          onFilter={(id) => setFilters((old) => ({ ...old, workspace_id: id }))}
        />
      </div>
    );
  const measuresControl = (
    <Segments
      label="Measure"
      options={measures}
      selected={metric}
      onChange={(key) => {
        setMetric(key);
        update({}, key);
      }}
    />
  );
  const selector = (
    <ReportFilters
      filters={filters}
      profile={profile}
      update={update}
      workspaces={scoped ? undefined : ctx.account.workspaces}
    />
  );
  const renderActivity = (data: ActivityReport) => {
    if (!data.current.requests)
      return (
        <section className="chart-empty">
          <h2>No activity in this period</h2>
          <small>
            Finished requests will appear here. Try a longer period to see
            earlier activity.
          </small>
        </section>
      );
    return profile ? (
      <ModelChart
        data={data}
        ctx={ctx}
        metric={metric}
        filters={filters}
        profile
      />
    ) : (
      <>
        <Metrics data={data} />
        {view === "summary" ? (
          <>
            <section className="account-panel">
              <div className="usage-heading">
                {measuresControl}
                <Link href={requestLink(filters)}>
                  View logs <Icon icon={ChevronRight} />
                </Link>
              </div>
              <ModelChart
                ctx={ctx}
                data={data}
                metric={metric}
                filters={filters}
                profile={false}
              />
            </section>
            <ModelBreakdown data={data} filters={filters} />
            <div className="activity-grid">
              <section className="account-panel">
                <h2>Top API tokens</h2>
                <TopGroups
                  ctx={ctx}
                  kind="token"
                  rows={data.tokens}
                  metric={metric}
                  scope={filters}
                />
              </section>
              {!scoped ? (
                <section className="account-panel">
                  <h2>Workspaces</h2>
                  <TopGroups
                    ctx={ctx}
                    kind="workspace"
                    rows={data.workspaces}
                    metric={metric}
                    scope={filters}
                  />
                </section>
              ) : (
                <section className="account-panel">
                  <h2>Request outcomes</h2>
                  <UsageChart
                    name="Request outcomes"
                    {...controlsFor(data, filters)}
                    format={compact}
                    series={[
                      {
                        label: "Completed",
                        values: data.trend.map((p) => p.completed),
                      },
                      {
                        label: "Other outcomes",
                        values: data.trend.map((p) => p.requests - p.completed),
                      },
                    ]}
                  />
                </section>
              )}
            </div>
          </>
        ) : (
          <Trends data={data} scope={filters} />
        )}
      </>
    );
  };
  return (
    <div className={"usage-report" + (profile ? " account-panel" : "")}>
      {profile ? (
        <header className="usage-heading">
          <h2>Usage summary</h2>
          {selector}
          {measuresControl}
          <Link
            href={summaryUrl("/activity", {
              ...filters,
              measure: metric,
            })}
          >
            View activity <Icon icon={ArrowRight} />
          </Link>
        </header>
      ) : (
        <div className="usage-heading">
          {navigation}
          {filters.mode === "evaluation" && (
            <Button variant="quiet" onClick={() => update({ mode: "live" })}>
              Exit evaluations
            </Button>
          )}
          <Updated time={data?.as_of} />
          {selector}
        </div>
      )}
      <Problem error={query.error} />
      {query.isPending && <p>Loading activity…</p>}
      {data && renderActivity(data)}
    </div>
  );
}
