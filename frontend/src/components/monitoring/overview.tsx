"use client";
import { useState, type ReactNode } from "react";
import { ArrowRight, ChevronRight } from "lucide-react";
import { Button, Icon, Label, Link, Select } from "@/ui/atoms";
import {
  type Change,
  type GetMonitoringParams,
  type Overview,
} from "@/lib/api/generated";
import { Workspace, type Context } from "../workspace";
import { Table } from "../resources";
import { getConnections, href } from "../connections";
import { quotaLabel, quotaStatus } from "../quota";
import { filters, modes, outcomes, requestLink, root } from "./links";
import {
  date,
  label,
  Lookup,
  ms,
  number,
  Problem,
  ratio,
  Refresh,
  Scope,
  usd,
} from "./shared";

import {
  accepted,
  unsuccessful,
  change,
  Summary,
  useWorkspaceMonitoring,
} from "./summary";
import { Trend } from "./trend";
function Breakdown({ data }: { data: Overview }) {
  const [view, set] = useState("targets");
  const target = view === "targets";
  const rows = target ? data.targets : data.connections;
  const link = (r: Change) =>
    requestLink({
      period: data.period,
      mode: data.mode,
      ...(target ? { target: r.name } : { connection: r.name }),
    });
  function difference(r: Change) {
    if (!r.previous?.requests || !r.current.requests) return null;
    return (
      unsuccessful(r.current) / r.current.requests -
      unsuccessful(r.previous) / r.previous.requests
    );
  }
  return (
    <section>
      <h2>Where outcomes changed</h2>
      <p className="monitor-help">
        {target
          ? "Grouped by the requested route, pool or connection."
          : "Grouped by the final answer connection when recorded. Request links include all calls using that connection."}{" "}
        Other outcomes include failures, deadlines, cancellations and
        interruptions.
      </p>
      <Table
        key={view}
        label={target ? "targets" : "connections"}
        rows={rows}
        empty="No matching traffic."
        tools={
          <Label>
            <Select
              aria-label="Group results by"
              value={view}
              onChange={(e) => set(e.target.value)}
            >
              <option value="targets">By target</option>
              <option value="connections">By connection</option>
            </Select>
          </Label>
        }
        columns={[
          {
            label: target ? "Target" : "Connection",
            value: (r) => r.name,
            render: (r) => <Link href={link(r)}>{r.name}</Link>,
          },
          {
            label: "Finished",
            value: (r) => r.current.requests,
            render: (r) => (
              <>
                {number(r.current.requests)}
                {r.previous && (
                  <small>Prev. {number(r.previous.requests)}</small>
                )}
              </>
            ),
          },
          {
            label: "Other",
            value: (r) => unsuccessful(r.current),
            render: (r) => (
              <>
                {number(unsuccessful(r.current))}
                <small>
                  {ratio(unsuccessful(r.current), r.current.requests)}
                </small>
              </>
            ),
          },
          {
            label: "Rate change",
            value: (r) => difference(r) ?? -2,
            render: (r) => {
              const d = difference(r);
              return d == null
                ? "—"
                : Math.abs(d) < 0.0005
                  ? "No change"
                  : (d > 0 ? "+" : "") + number(d * 100) + " pp";
            },
          },
          { label: "Recovered", value: (r) => r.current.recovered },
          {
            label: "p95",
            value: (r) => r.current.p95_ms ?? -1,
            render: (r) => (
              <>
                {ms(r.current.p95_ms)}
                <small>{change(r.current.p95_ms, r.previous?.p95_ms)}</small>
              </>
            ),
          },
          {
            label: "Acceptance",
            value: (r) => accepted(r.current) ?? -1,
            render: (r) => (
              <>
                {ratio(r.current.accepted, r.current.rated)}
                <small>{number(r.current.rated)} rated</small>
              </>
            ),
          },
          {
            label: "Details",
            render: (r) => (
              <Link
                variant="quiet"
                href={link(r)}
                aria-label={"Requests for " + r.name}
              >
                <Icon icon={ChevronRight} />
              </Link>
            ),
          },
        ]}
      />
    </section>
  );
}
function Measures({ data }: { data: Overview }) {
  const m = data.current;
  const scope = { period: data.period, mode: data.mode };
  const outcome = (name: string) => (
    <Link
      href={requestLink({
        ...scope,
        outcome: outcomes.find((value) => value === name),
      })}
    >
      {label(name)}
    </Link>
  );
  const group = (title: string, values: [ReactNode, ReactNode][]) => (
    <section>
      <h3>{title}</h3>
      <dl className="monitor-values">
        {values.map(([k, v], i) => (
          <div key={i}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
  return (
    <section>
      <h2>Quality and usage</h2>
      <div className="monitor-groups">
        {group("Outcomes", [
          ...Object.entries(m.outcomes).map(([k, v]): [ReactNode, string] => [
            outcome(k),
            number(v),
          ]),
          ["Retries", number(m.retries)],
          [
            <Link
              key="rejected"
              href={requestLink({ ...scope, feedback: "rejected" })}
            >
              Rejected by app
            </Link>,
            number(m.rated - m.accepted),
          ],
        ])}
        {group("Structured output", [
          ["Valid attempts", number(m.checked - m.invalid)],
          [
            <Link
              key="invalid"
              href={requestLink({ ...scope, validation: "invalid" })}
            >
              Invalid attempts
            </Link>,
            number(m.invalid),
          ],
          ["Unchecked attempts", number(m.unchecked)],
          ["Valid final answers", number(m.final_valid)],
          ["Invalid final answers", number(m.final_checked - m.final_valid)],
          ["Unchecked final answers", number(m.final_unchecked)],
        ])}
        {group("Provider calls", [
          ["Answers", number(m.calls - m.classifiers - m.evaluators)],
          ["Classifications", number(m.classifiers)],
          ["Evaluations", number(m.evaluators)],
          [
            "Decision cache",
            number(m.decision_hits) + " of " + number(m.lookup_count),
          ],
          ["Web operations", number(m.web_operations)],
          ["Completed searches", number(m.searches)],
        ])}
        {group("Consumption", [
          ["Classifier tokens", number(m.classifier_tokens)],
          ["Evaluator tokens", number(m.evaluator_tokens)],
          ["Cached input", number(m.cached_input_tokens)],
          ["Reasoning", number(m.reasoning_tokens)],
          ["Unpriced requests", number(m.unknown_prices)],
          ["Tokens per accepted", number(m.tokens_per_accepted)],
          ["USD per accepted", usd(m.usd_per_accepted)],
        ])}
      </div>
      <p className="monitor-help">
        All dispatched calls count, including retries. Cached input and
        reasoning can overlap reported totals. Estimates exclude unknown
        subscription charges. Per-acceptance figures require complete feedback
        and usage, plus known prices for USD.
      </p>
      <details>
        <summary>Latency by outcome and phase</summary>
        <p className="monitor-help">
          Phases can overlap. First provider token starts at dispatch. First
          client output starts at request arrival.
        </p>
        <table aria-label="Latency by outcome and phase">
          <thead>
            <tr>
              {["Measure", "Samples", "p50", "p95", "p99"].map((k) => (
                <th key={k} scope="col">
                  {k}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {Object.entries(data.latency)
              .sort(([a], [b]) => a.localeCompare(b))
              .map(([key, v]) => (
                <tr key={key}>
                  <th scope="row">
                    {key === "first_provider"
                      ? "First provider token"
                      : key === "first_output"
                        ? "First client output"
                        : label(key.replace(".", " · "))}
                  </th>
                  <td>{number(v.samples)}</td>
                  <td>{ms(v.p50_ms)}</td>
                  <td>{ms(v.p95_ms)}</td>
                  <td>{ms(v.p99_ms)}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </details>
    </section>
  );
}
function Capacity({ data, ctx }: { data: Overview; ctx: Context }) {
  const connections = getConnections(ctx.data);
  return (
    <section>
      <h2>Current capacity</h2>
      <p className="monitor-help">
        Latest observations across all traffic. Quotas older than five minutes
        are marked stale. Unknown capacity can still be limited.
      </p>
      <p className="monitor-help">
        <Link href="/jobs">Background jobs</Link> · {number(data.queue.queued)}{" "}
        queued · {number(data.queue.running)} running ·{" "}
        {number(data.queue.cancelling)} cancelling
        {data.queue.queued > 0 && (
          <> · Oldest wait {ms(data.queue.oldest_seconds * 1000)}</>
        )}
        {data.queue.overdue > 0 && <> · {number(data.queue.overdue)} overdue</>}
      </p>
      <Table
        label="capacity"
        rows={data.capacity}
        empty="Connect a provider to see capacity."
        columns={[
          {
            label: "Connection",
            value: (r) => r.name,
            render: (r) => {
              const c = connections.find((c) => c.name === r.name);
              return (
                <>
                  {c ? <Link href={href(c)}>{r.name}</Link> : r.name}
                  <small>{r.pool && "Pool · " + r.pool}</small>
                </>
              );
            },
          },
          {
            label: "Active",
            value: (r) => r.active,
            render: (r) =>
              number(r.active) +
              (r.limit != null ? " / " + number(r.limit) : ""),
          },
          {
            label: "Remaining",
            render: (r) =>
              r.quota?.windows.length
                ? r.quota.windows.map((w, i) => (
                    <div key={i}>
                      {quotaLabel(w)} ·{" "}
                      {w.resets_at && w.resets_at <= data.as_of
                        ? "Expired"
                        : w.remaining != null
                          ? number(w.remaining)
                          : w.used_percent != null
                            ? number(Math.max(0, 100 - w.used_percent)) + "%"
                            : "Unknown"}
                    </div>
                  ))
                : "Unknown",
          },
          {
            label: "Resets",
            render: (r) =>
              r.quota?.windows.length
                ? r.quota.windows.map((w, i) => (
                    <div key={i}>
                      {w.resets_at
                        ? w.resets_at <= data.as_of
                          ? "Reset time passed"
                          : date(w.resets_at)
                        : "Unknown"}
                    </div>
                  ))
                : "Unknown",
          },
          {
            label: "Credits",
            value: (r) => r.quota?.reset_credits ?? -1,
            render: (r) => number(r.quota?.reset_credits),
          },
          {
            label: "Last check",
            value: (r) => r.quota?.checked_at ?? -1,
            render: (r) =>
              r.quota ? (
                <>
                  {date(r.quota.checked_at)}
                  {r.quota.model && <small>Model · {r.quota.model}</small>}
                </>
              ) : (
                "Unknown"
              ),
          },
          {
            label: "Quota",
            render: (r) => quotaStatus(r, data.as_of),
          },
        ]}
      />
      <details>
        <summary>Project slots and recent reset decisions</summary>
        <div className="monitor-groups">
          <section>
            <h3>Active requests and limits</h3>
            <dl className="monitor-values">
              {Object.entries(data.project_limits).map(([k, v]) => (
                <div key={k}>
                  <dt>{k === "_personal" ? "Personal workspace" : k}</dt>
                  <dd>
                    {number(data.projects[k] ?? 0)} / {number(v)}
                  </dd>
                </div>
              ))}
            </dl>
          </section>
          <section>
            <h3>Reset decisions in this period</h3>
            {data.resets.length ? (
              <dl className="monitor-values">
                {data.resets.map((r, i) => (
                  <div key={i}>
                    <dt>{date(r.at)}</dt>
                    <dd>{label(r.outcome)}</dd>
                  </div>
                ))}
              </dl>
            ) : (
              <p>No reset attempts recorded.</p>
            )}
          </section>
        </div>
      </details>
    </section>
  );
}
function Dashboard({ ctx }: { ctx: Context }) {
  const { period, mode } = filters(new URLSearchParams(location.search));
  const params: GetMonitoringParams = { period, mode };
  const q = useWorkspaceMonitoring(ctx, params);
  const data = q.data;
  const warnings = data
    ? [...data.targets, ...data.connections].filter(
        (row) => row.warnings.length,
      )
    : [];
  return (
    <div className="monitor">
      <div className="monitor-bar">
        <form method="get" action={root}>
          <Scope value={params} />
          <Button type="submit">Apply</Button>
        </form>
        <Lookup params={params} />
        <Link href={requestLink(params)} variant="primary">
          View requests
          <Icon icon={ArrowRight} />
        </Link>
      </div>
      <div className="monitor-bar">
        <strong>{modes[mode ?? "live"]}</strong>
        <Refresh
          time={data?.as_of}
          busy={q.isFetching}
          refresh={() => void q.refetch()}
        />
      </div>
      <Problem error={q.error} />
      {q.isPending && <p role="status">Loading monitoring…</p>}
      {data && (
        <>
          {data.available_since != null &&
            data.start < data.available_since && (
              <small>
                Partial period. Workspace registered{" "}
                {date(data.available_since)}.
              </small>
            )}
          {data.exhausted_pools.map((pool) => (
            <p key={pool} className="monitor-alert">
              Every connection in <Link href={"/pools/" + pool}>{pool}</Link>{" "}
              has exhausted its reported quota.{" "}
              <Link href={requestLink({ ...params, pool })}>
                Inspect requests
              </Link>
            </p>
          ))}
          {warnings.map((r) => (
            <p key={r.name} className="monitor-alert">
              <Link
                href={requestLink({
                  ...params,
                  ...(r.name.includes("/")
                    ? { target: r.name }
                    : { connection: r.name }),
                })}
              >
                {r.name}
              </Link>{" "}
              · {r.warnings.join(" ")}
            </p>
          ))}
          {data.current.requests + data.current.pending ? (
            <>
              <Summary data={data} />
              <Trend data={data} />
              <Breakdown data={data} />
              <Measures data={data} />
              <small>
                Journal and {number(data.summarized_hours)} summarized hours
                {data.last_rollup
                  ? " · Last summary " + date(data.last_rollup)
                  : ""}
                . Retained for up to 30 days.
              </small>
            </>
          ) : (
            <section className="monitor-empty">
              <h2>
                {mode === "evaluation"
                  ? "No evaluations in this period"
                  : "No requests in this period"}
              </h2>
              <p>
                After the first admitted request, copy{" "}
                <code>X-AI-Trace-ID</code> from the response headers and paste
                it above. Requests rejected before admission have only an{" "}
                <code>X-Request-ID</code> for the operator log.
              </p>
            </section>
          )}
          <Capacity data={data} ctx={ctx} />
        </>
      )}
    </div>
  );
}
export function Monitoring() {
  return (
    <Workspace title="Monitoring">{(ctx) => <Dashboard ctx={ctx} />}</Workspace>
  );
}
