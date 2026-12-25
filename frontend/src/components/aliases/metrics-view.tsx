"use client";

import { FailoverMetrics } from "./failover-metrics";
import { OutcomeTable } from "./outcome-table";
import { traceLink } from "@/components/monitoring/links";
import { Link } from "@/ui/atoms";
import type { Report } from "@/lib/api/generated";
import { DetailList } from "@/ui/organisms/detail";
import { Table } from "@/ui/organisms/table";
import { usd } from "@/components/monitoring/format";
import { time, number, ms } from "./format";

export function MetricsView({ data }: Readonly<{ data: Report }>) {
  const m = data.metrics;
  return (
    <>
      <p>
        Current policy · {data.policy_id} · {number(m.requests)} finished
        requests sent directly to this alias. Latency percentiles are
        approximate. Evaluation runs are excluded.
      </p>
      {m.requests > 0 && (
        <>
          <DetailList
            className="facts"
            items={[
              ["Completed", number(m.completed) + " / " + number(m.requests)],
              [
                "Application accepted",
                m.rated
                  ? number(m.accepted) + " / " + number(m.rated) + " rated"
                  : "No ratings",
              ],
              [
                "Retries",
                number(m.retries) + " · " + number(m.recovered) + " recovered",
              ],
              [
                "Timeouts / cancellations",
                number(m.timed_out) + " / " + number(m.cancelled),
              ],
              [
                "Latency p50 / p95 / p99",
                [m.p50_ms, m.p95_ms, m.p99_ms].map(ms).join(" / "),
              ],
              ["Gateway overhead p95", ms(m.p95_router_ms)],
              [
                "Structured answers",
                m.checked +
                  " checked · " +
                  m.invalid +
                  " invalid · " +
                  m.unchecked +
                  " unchecked",
              ],
              [
                "Reported tokens",
                number(m.tokens) + " · " + m.unknown_usage + " unknown",
              ],
              [
                "Cached input / reasoning",
                number(m.cached_input_tokens) +
                  " / " +
                  number(m.reasoning_tokens),
              ],
              [
                "Response hits / misses",
                number(m.response_hits ?? 0) +
                  " / " +
                  number(m.response_misses ?? 0),
              ],
              ["Shared responses", number(m.response_coalesced ?? 0)],
              [
                "Refreshes / bypasses",
                number(m.response_refreshes ?? 0) +
                  " / " +
                  number(m.response_bypasses ?? 0),
              ],
              ["Decision cache hits", number(m.decision_hits)],
              [
                "Classifier / evaluator tokens",
                number(m.classifier_tokens) +
                  " / " +
                  number(m.evaluator_tokens),
              ],
              [
                "Searches / all web operations",
                number(m.searches) + " / " + number(m.web_operations),
              ],
              ["Known API spend", usd(m.usage_estimate_usd)],
              ["Tokens per accepted answer", number(m.tokens_per_accepted)],
              ["Cost per accepted answer", usd(m.usd_per_accepted)],
            ]}
          />
          <small>
            Latency covers completed requests. Gateway overhead excludes
            observed upstream time. Per-acceptance metrics require feedback on
            every delivered answer. Subscription cost and missing prices remain
            unknown.
          </small>
          <FailoverMetrics metrics={m.failover} />
          {Object.keys(data.variants ?? {}).length > 0 && (
            <>
              <h3>Rollout results</h3>
              <OutcomeTable by="variant" results={data.variants} />
              <small>
                Counts use the assigned path, including fallbacks. Held requests
                used the control after an acceptance drop.
              </small>
            </>
          )}
          <OutcomeTable by="model" results={data.models} />
        </>
      )}
      {data.recommendations.length > 0 && (
        <>
          <h3>Recommendations</h3>
          <ul>
            {data.recommendations.map((v) => (
              <li key={v}>{v}</li>
            ))}
          </ul>
        </>
      )}
      <h3>Recent executions across versions</h3>
      <small>
        Includes requests through parent aliases. Each row shows the original
        request, final model and total time.
      </small>
      <Table
        label="executions"
        rows={data.recent}
        empty="No requests in this period."
        columns={[
          {
            label: "Execution",
            value: (r) => r.trace_id,
            render: (r) => (
              <>
                {time(r.created)}
                <small>
                  <Link href={traceLink(r.trace_id)}>{r.trace_id}</Link>
                </small>
              </>
            ),
          },
          {
            label: "Requested alias",
            value: (r) => r.requested,
          },
          {
            label: "Final model",
            value: (r) => r.model ?? "—",
            render: (r) => (
              <>
                {r.model ?? "—"}
                <small>{r.effort}</small>
              </>
            ),
          },
          {
            label: "Outcome",
            value: (r) => r.outcome,
            render: (r) => (
              <>
                {r.outcome}
                <small>
                  {[r.benchmark && "Evaluation", r.variant]
                    .filter(Boolean)
                    .join(" · ")}
                </small>
              </>
            ),
          },
          {
            label: "Time",
            value: (r) => r.latency_ms,
            render: (r) => ms(r.latency_ms),
          },
          { label: "Attempts", value: (r) => r.attempts },
          { label: "Tokens", render: (r) => number(r.tokens) },
          {
            label: "Feedback",
            render: (r) => {
              if (r.accepted == null) return "—";
              if (r.accepted) return "Accepted";
              return "Rejected";
            },
          },
        ]}
      />
    </>
  );
}
