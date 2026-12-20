"use client";

import { CostView } from "../costs/report";
import { params as costParams } from "../costs/shared";
import { useState } from "react";
import {
  useActivity,
  controlsFor,
  ReportFilters,
  price,
  workspaceName,
} from "../monitoring/report";
import { ArrowRight, ChevronRight } from "lucide-react";
import {
  Account,
  Workspace,
  type AccountContext,
  type Context,
} from "../workspace";
import { Button, Icon, Link } from "@/ui/atoms";
import { Table } from "@/ui/organisms/table";
import { seriesColor, Sparkline, UsageChart } from "@/ui/organisms/usage-chart";
import { workspaceHref } from "@/lib/navigation";
import {
  type ActivityGroup,
  type ActivityReport,
  type GetAccountActivityParams,
  type GetAccountActivityPeriod,
  type Usage,
} from "@/lib/api/generated";
import { periods, requestLink, tracePattern } from "../monitoring/links";
import { number, Problem, usd, Updated } from "../monitoring/shared";

const measures = {
  tokens: "Tokens",
  requests: "Requests",
  estimated_usd: "API spend",
};
type Measure = keyof typeof measures;
type Filters = GetAccountActivityParams;
type Scope = Context | AccountContext;
const compact = (v: number) =>
  v.toLocaleString(undefined, {
    notation: "compact",
    maximumFractionDigits: 2,
  });
const format = (m: Measure, n: number | null) =>
  n == null ? "—" : m === "estimated_usd" ? price(n) : compact(n);
function summaryUrl(base: string, filters: Filters, view?: string) {
  const values = new URLSearchParams();
  Object.entries(filters).forEach(([key, value]) => {
    if (value) values.set(key, value);
  });
  if (view && view !== "summary") values.set("view", view);
  return base + "?" + values.toString();
}

function initialFilters(ctx: Scope, profile: boolean): Filters {
  const search = new URLSearchParams(location.search);
  const period = search.get("period") as GetAccountActivityPeriod;
  const id = search.get("workspace_id");
  return {
    period: Object.hasOwn(periods, period) ? period : profile ? "7d" : "24h",
    mode:
      !profile && search.get("mode") === "evaluation" ? "evaluation" : "live",
    ...(!profile && !("owner" in ctx.data) && id && tracePattern.test(id)
      ? { workspace_id: id }
      : {}),
  };
}

function Segments<T extends string>({
  label,
  options,
  selected,
  onChange,
}: {
  label: string;
  options: Record<T, string>;
  selected: T;
  onChange: (v: T) => void;
}) {
  return (
    <div role="group" aria-label={label} className="segments">
      {(Object.keys(options) as T[]).map((key) => (
        <Button
          key={key}
          type="button"
          aria-pressed={key === selected}
          onClick={() => onChange(key)}
        >
          {options[key]}
        </Button>
      ))}
    </div>
  );
}
function apiCalls(m: {
  calls: number;
  local?: number;
  subscriptions?: number;
}) {
  return Math.max(0, m.calls - (m.subscriptions ?? 0) - (m.local ?? 0));
}

function Coverage({ usage, metric }: { usage: Usage; metric: Measure }) {
  if (!usage.calls) return null;
  if (metric === "tokens" && usage.reported < usage.calls)
    return (
      <small>
        Token counts reported for {number(usage.reported)} of{" "}
        {number(usage.calls)} calls.
      </small>
    );
  if (metric === "requests")
    return (
      <small>Each request counts once under its final answer model.</small>
    );
  return (
    <small>
      Includes reported usage from retries, classifiers and evaluators.
    </small>
  );
}

function TopGroups({
  rows,
  metric,
  kind,
  scope,
  ctx,
}: {
  rows: ActivityGroup[];
  metric: Measure;
  kind: "model" | "token" | "workspace";
  scope: Filters;
  ctx: Scope;
}) {
  const ranked = rows
    .map((r, color) => ({ r, color }))
    .filter(({ r }) => r.id != null && available(r, metric));
  const top = ranked[0]?.r[metric] || 1;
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
                [kind === "token" ? "token_id" : "model"]: r.id,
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
      {!ranked.length && (
        <li>
          {metric === "estimated_usd"
            ? "No spend recorded"
            : metric === "tokens"
              ? "No token counts reported"
              : "No requests recorded"}
        </li>
      )}
    </ol>
  );
}
function available(row: Usage, metric: Measure) {
  if (metric === "estimated_usd") return row.estimated_usd != null;
  if (metric === "tokens") return row.reported > 0;
  return row.requests > 0;
}
function ModelChart({
  data,
  metric,
  filters,
  profile,
  ctx,
}: {
  data: ActivityReport;
  metric: Measure;
  filters: Filters;
  profile: boolean;
  ctx: Scope;
}) {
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

function ModelBreakdown({
  data,
  filters,
}: {
  data: ActivityReport;
  filters: Filters;
}) {
  if (!data.model_totals.length) return null;
  return (
    <section className="account-panel model-breakdown" id="model-activity">
      <h2>
        Model activity <small>({data.model_totals.length})</small>
      </h2>
      <Table
        label="model activity"
        rows={data.model_totals}
        rowId={(m) => m.name}
        empty="No matching models."
        columns={[
          {
            label: "Model",
            value: (m) => m.name,
            render: (m) => (
              <Link href={requestLink({ ...filters, model: m.name })}>
                {m.name}
              </Link>
            ),
          },
          { label: "Requests", value: (m) => m.requests },
          { label: "Completed", value: (m) => m.completed },
          { label: "Provider calls", value: (m) => m.calls },
          {
            label: "Tokens",
            value: (m) => (m.reported ? m.tokens : -1),
            render: (m) =>
              m.reported ? (
                <>
                  {number(m.tokens)}
                  {m.reported < m.calls && (
                    <small>
                      {number(m.reported)} of {number(m.calls)} calls reported
                    </small>
                  )}
                </>
              ) : (
                "Not reported"
              ),
          },
          {
            label: "Known API spend",
            value: (m) => m.estimated_usd ?? -1,
            render: (m) => format("estimated_usd", m.estimated_usd),
          },
        ]}
      />
    </section>
  );
}

function Metrics({ data }: { data: ActivityReport }) {
  function metric(
    label: string,
    read: (m: Usage) => number | null,
    display: (n: number) => string = compact,
    hint?: string,
  ) {
    const value = read(data.current);
    const previous = data.previous && read(data.previous);
    const change =
      !hint && value != null && previous != null && previous > 0
        ? Math.round((value / previous - 1) * 100)
        : null;
    return (
      <div className="activity-metric" title={hint}>
        <dt>{label}</dt>
        <dd>
          <span>{value == null ? "—" : display(value)}</span>
          <Sparkline values={data.trend.map(read)} />
        </dd>
        <small>
          {change != null
            ? (change > 0 ? "+" : "") + change + "% vs. previous"
            : (hint ?? (value == null ? "Not reported" : "No prior data"))}
        </small>
      </div>
    );
  }
  return (
    <dl className="activity-metrics">
      {metric("Requests", (m) => m.requests)}
      {metric(
        "Token volume",
        (m) => (m.reported ? m.tokens : null),
        compact,
        data.current.reported && data.current.reported < data.current.calls
          ? "Partial usage"
          : undefined,
      )}
      {metric("Known API spend", (m) => m.estimated_usd, price)}
      {metric(
        "Cached input",
        (m) => (m.cache_input ? (100 * m.cached_tokens) / m.cache_input : null),
        (n) => number(n) + "%",
        "Of cache-aware inputs",
      )}
      {metric(
        "Completion rate",
        (m) => (m.requests ? (100 * m.completed) / m.requests : null),
        (n) => number(n) + "%",
        number(data.current.completed) + " completed",
      )}
    </dl>
  );
}

function Trends({ data, scope }: { data: ActivityReport; scope: Filters }) {
  const chart = (
    title: string,
    read: Record<string, (value: Usage) => number>,
    empty?: string,
  ) => (
    <section className="account-panel">
      <h2>{title}</h2>
      {empty ? (
        <div className="chart-empty">{empty}</div>
      ) : (
        <UsageChart
          name={title}
          {...controlsFor(data, scope)}
          format={compact}
          series={Object.entries(read).map(([label, fn]) => ({
            label,
            values: data.trend.map(fn),
          }))}
        />
      )}
    </section>
  );
  return (
    <div className="activity-grid">
      {chart("Request outcomes", {
        Completed: (r) => r.completed,
        "Other outcomes": (r) => r.requests - r.completed,
      })}
      {chart(
        "Token breakdown",
        {
          "Uncached input": (r) =>
            Math.max(0, r.input_tokens - r.cached_tokens),
          "Cached input": (r) => r.cached_tokens,
          Output: (r) => r.output_tokens,
        },
        data.current.reported ? undefined : "No token counts were reported.",
      )}
      {chart("Provider calls", {
        API: (r) => apiCalls(r),
        Subscription: (r) => r.subscriptions,
        Local: (r) => r.local ?? 0,
      })}
      {chart(
        "Decision cache",
        {
          "Cache hits": (r) => r.decision_hits,
          "Cache misses": (r) => r.lookups - r.decision_hits,
        },
        data.current.lookups
          ? undefined
          : "No decision cache lookups in this period.",
      )}
    </div>
  );
}

const accountViews = { summary: "Overview", trends: "Trends", costs: "Costs" };
const workspaceViews = { ...accountViews, summary: "Summary" };
function isWorkspace(ctx: Scope): ctx is Context {
  return "owner" in ctx.data;
}
export function Report({
  ctx,
  profile = false,
}: {
  ctx: Scope;
  profile?: boolean;
}) {
  const [filters, change] = useState(() => initialFilters(ctx, profile));
  const [metric, setMetric] = useState<Measure>(() => {
    const measure = new URLSearchParams(location.search).get(
      "measure",
    ) as Measure;
    return Object.hasOwn(measures, measure) ? measure : "tokens";
  });
  const scoped = isWorkspace(ctx);
  const views = scoped ? workspaceViews : accountViews;
  const [view, setView] = useState(() => {
    const key = new URLSearchParams(location.search).get("view");
    return !profile && key && Object.hasOwn(views, key) ? key : "summary";
  });
  const query = useActivity(
    scoped,
    { ...filters, measure: metric },
    view !== "costs",
  );
  const data = query.data;
  function update(patch: Filters, measure = metric, nextView = view) {
    setView(nextView);
    const next = { ...filters, ...patch };
    change(next);
    history.replaceState(
      null,
      "",
      nextView === "costs"
        ? location.pathname +
            costParams({
              workspace_id: next.workspace_id,
              traffic: next.mode === "evaluation" ? "evaluation" : undefined,
            })
        : summaryUrl(location.pathname, { ...next, measure }, nextView),
    );
  }
  if (view === "costs")
    return (
      <div className="usage-report">
        <nav
          className="section-tabs"
          aria-label={scoped ? "Overview views" : "Activity views"}
        >
          {Object.entries(views).map(([key, label]) => (
            <Button
              key={key}
              variant="quiet"
              aria-pressed={view === key}
              onClick={() => {
                if (key !== view) update({}, metric, key);
              }}
            >
              {label}
            </Button>
          ))}
        </nav>
        <CostView
          ctx={ctx}
          onFilter={(id) => change((old) => ({ ...old, workspace_id: id }))}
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
  return (
    <div className={"usage-report" + (profile ? " account-panel" : "")}>
      {profile ? (
        <header className="usage-heading">
          <h2>Usage summary</h2>
          {selector}
          {measuresControl}
          <Link
            href={summaryUrl("/account/activity", {
              ...filters,
              measure: metric,
            })}
          >
            View activity <Icon icon={ArrowRight} />
          </Link>
        </header>
      ) : (
        <div className="usage-heading">
          <nav
            className="section-tabs"
            aria-label={scoped ? "Overview views" : "Activity views"}
          >
            {Object.entries(views).map(([key, label]) => (
              <Button
                key={key}
                variant="quiet"
                aria-pressed={key === view}
                onClick={() => update({}, metric, key)}
              >
                {label}
              </Button>
            ))}
          </nav>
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
      {data &&
        (!data.current.requests ? (
          <section className="chart-empty">
            <h2>No activity in this period</h2>
            {scoped &&
              !Object.keys(ctx.data.providers).length &&
              !ctx.data.subscriptions.length && (
                <Link href="/providers/connections">
                  Connect your first provider
                </Link>
              )}
            <small>
              Finished requests will appear here. Try a longer period to see
              earlier activity.
            </small>
          </section>
        ) : profile ? (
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
                            values: data.trend.map(
                              (p) => p.requests - p.completed,
                            ),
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
        ))}
    </div>
  );
}

export function AccountActivity() {
  return <Account title="Activity">{(ctx) => <Report ctx={ctx} />}</Account>;
}
export function WorkspaceOverview() {
  return (
    <Workspace title="Overview">{(ctx) => <Report ctx={ctx} />}</Workspace>
  );
}
