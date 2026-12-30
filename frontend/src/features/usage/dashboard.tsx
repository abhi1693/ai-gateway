"use client";

import { useState } from "react";
import { useQuery, keepPreviousData } from "@tanstack/react-query";
import { SlidersHorizontal, RefreshCw } from "lucide-react";
import {
  getGetWorkspaceUsageReportQueryOptions,
  type UsageReport,
} from "@/lib/api/generated";
import { Button, Icon, Form, Input } from "@/ui/atoms";
import { IconButton, Select } from "@/ui/molecules";
import { Field } from "@/ui/molecules/fields";
import { Segments } from "@/ui/molecules/segments";
import { Problem } from "@/features/monitoring/problem";
import { Updated } from "@/features/monitoring/updated";
import { number } from "@/features/monitoring/format";
import { usd } from "@/features/costs/spend";
import { periods } from "@/features/monitoring/links";
import {
  axisName,
  dimensions,
  metrics,
  type Filters,
  type Metric,
} from "./analysis";
import { Rankings } from "./rankings";
import { Breakdown } from "./breakdown";
import { History } from "./history";
import "./usage.css";

const keys = Object.keys(dimensions) as (keyof typeof dimensions)[];
function Controls({
  data,
  filters,
  update,
}: Readonly<{
  data?: UsageReport;
  filters: Filters;
  update: (patch: Filters) => void;
}>) {
  return (
    <Form
      className="account-panel usage-fields"
      key={JSON.stringify([...keys.map((k) => filters[k]), filters.chat_id])}
      onSubmit={(form) => {
        const next: Filters = {};
        for (const key of [...keys, "chat_id"] as const)
          next[key] = String(form.get(key) ?? "").trim() || undefined;
        update(next);
      }}
    >
      {keys.map((key) => (
        <Field label={dimensions[key]} key={key}>
          {(props) => (
            <Select {...props} name={key} defaultValue={filters[key] ?? ""}>
              <option value="">All</option>
              {data?.choices[key]?.map((value) => (
                <option key={value} value={value}>
                  {axisName(data, key, value)}
                </option>
              ))}
            </Select>
          )}
        </Field>
      ))}
      <Field label="Playground chat ID">
        {(props) => (
          <Input
            {...props}
            name="chat_id"
            maxLength={256}
            defaultValue={filters.chat_id ?? ""}
          />
        )}
      </Field>
      <Button type="submit" variant="primary">
        Apply filters
      </Button>
    </Form>
  );
}

function Summary({ data }: Readonly<{ data: UsageReport }>) {
  const t = data.total;
  return (
    <>
      <dl className="account-panel usage-totals">
        {Object.entries({
          Requests: number(t.requests),
          "Provider calls": number(t.calls),
          "Total tokens": number(t.tokens),
          "Known spend": usd(t.cost),
          "Prompt cache reads": number(t.hits),
          "Cache savings": usd(t.saved),
        }).map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {(t.unpriced > 0 || t.missing_tokens > 0) && (
        <small>
          {number(t.unpriced)} API calls without a complete price ·{" "}
          {number(t.missing_tokens)} calls without token totals. Only known
          amounts are included.
        </small>
      )}
      {data.truncated && (
        <p role="status">
          Only the first 1,000 groups are shown. Narrow the filters to export a
          complete breakdown.
        </p>
      )}
    </>
  );
}

export function Dashboard({
  period,
  mode,
  change,
}: Readonly<{
  period: Filters["period"];
  mode: Filters["mode"];
  change: (patch: Pick<Filters, "mode" | "period">) => void;
}>) {
  const [params, setParams] = useState<Filters>({
    rows: "provider",
    columns: "period",
  });
  const [metric, setMetric] = useState<Metric>("tokens");
  const [open, setOpen] = useState(false);
  const [table, setTable] = useState(true);
  const filters = { ...params, period, mode };
  function update(patch: Filters) {
    setParams((old) => ({ ...old, page: 1, ...patch }));
  }
  const query = useQuery({
    ...getGetWorkspaceUsageReportQueryOptions(filters),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const { data } = query;
  const active = [...keys, "chat_id" as const].filter((k) => filters[k]);
  function reset() {
    update(Object.fromEntries(active.map((k) => [k, undefined])));
  }
  return (
    <>
      <div className="usage-heading">
        <Segments<Metric>
          label="Usage metric"
          options={metrics}
          selected={metric}
          onChange={setMetric}
        />
        <div className="report-filters">
          <Select
            aria-label="Usage period"
            value={period}
            onChange={(e) => {
              update({});
              change({ period: e.target.value as Filters["period"] });
            }}
          >
            {Object.entries(periods).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </Select>
          <Select
            aria-label="Traffic"
            value={mode}
            onChange={(e) => {
              update({});
              change({
                mode: e.target.value === "evaluation" ? "evaluation" : "live",
              });
            }}
          >
            <option value="live">Live traffic</option>
            <option value="evaluation">Evaluations</option>
          </Select>
          <Button aria-expanded={open} onClick={() => setOpen(!open)}>
            <Icon icon={SlidersHorizontal} />
            Filters{active.length ? " (" + active.length + ")" : ""}
          </Button>
          <IconButton
            icon={RefreshCw}
            label="Refresh usage"
            disabled={query.isFetching}
            onClick={() => void query.refetch()}
          />
        </div>
      </div>
      {open && (
        <Controls
          data={data}
          filters={filters}
          update={(patch) => {
            update(patch);
            setOpen(false);
          }}
        />
      )}
      {active.length > 0 && (
        <div className="report-filters">
          {active.map((k) => (
            <Button key={k} onClick={() => update({ [k]: undefined })}>
              {k === "chat_id" ? "Chat" : dimensions[k]} ·{" "}
              {k === "chat_id" || !data
                ? filters[k]
                : axisName(data, k, filters[k] ?? null)}{" "}
              ×
            </Button>
          ))}
          <Button variant="quiet" onClick={reset}>
            Clear filters
          </Button>
        </div>
      )}
      <Problem error={query.error}>
        <Button onClick={() => void query.refetch()}>Retry</Button>
      </Problem>
      {query.isFetching && <small role="status">Loading usage…</small>}
      {data && (
        <div
          className="usage-content"
          inert={query.isPlaceholderData}
          aria-busy={query.isPlaceholderData}
        >
          {!data.total.requests ? (
            <section className="chart-empty">
              <h2>No matching provider calls</h2>
              <p>Try another time range or clear the filters.</p>
            </section>
          ) : (
            <>
              <Summary data={data} />
              <div className="activity-grid">
                <section className="account-panel usage-panel">
                  <h2>{metrics[metric]} by model</h2>
                  <Rankings rows={data.models} metric={metric} />
                </section>
                <section className="account-panel usage-panel">
                  <h2>{metrics[metric]} by project</h2>
                  <Rankings
                    rows={data.projects.map((r) => ({
                      ...r,
                      label: axisName(data, "project", r.label),
                    }))}
                    metric={metric}
                  />
                </section>
              </div>
              <Breakdown
                data={data}
                filters={filters}
                update={update}
                metric={metric}
                table={table}
                setTable={setTable}
              />
              <History data={data} filters={filters} update={update} />
            </>
          )}
          <div className="usage-heading">
            <small>
              Provider calls only. A prompt cache read counts one call with
              cached input.
            </small>
            <Updated time={data.as_of} />
          </div>
        </div>
      )}
    </>
  );
}
