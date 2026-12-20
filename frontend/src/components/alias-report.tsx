"use client";
import { visit } from "@/lib/navigation";
import { requestLink, traceLink } from "./monitoring/links";
import { useState, type ReactNode } from "react";
import { poll } from "@/lib/api/polling";
import { RotateCcw } from "lucide-react";
import { Button, Label, Link, Select } from "@/ui/atoms";
import {
  useGetAliasReport,
  useUpdateAlias,
  type Report,
} from "@/lib/api/generated";
import { Confirm, Facts, Table } from "./resources";
import { Panel, type Context } from "./workspace";
import { AliasEvaluation } from "./alias-evaluation";

const number = (value: number | null) =>
  value == null
    ? "—"
    : value.toLocaleString(undefined, { maximumFractionDigits: 2 });
const ms = (value: number | null) =>
  value == null ? "—" : number(value) + " ms";
export const usd = (value: number | null | undefined) =>
  value == null
    ? "Unknown"
    : value.toLocaleString("en-US", {
        style: "currency",
        currency: "USD",
        maximumFractionDigits: 8,
      });
const time = (value: number) => new Date(value * 1000).toLocaleString();

function MetricsView({ data }: { data: Report }) {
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
          <Facts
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
          {Object.keys(data.variants ?? {}).length > 0 && (
            <>
              <h3>Rollout results</h3>
              <Table
                label="rollout results"
                rows={Object.entries(data.variants)}
                empty="No rollout results."
                columns={[
                  { label: "Assigned path", value: ([name]) => name },
                  {
                    label: "Completed",
                    render: ([, r]) => r.completed + " / " + r.requests,
                  },
                  {
                    label: "Accepted",
                    render: ([, r]) =>
                      r.rated ? r.accepted + " / " + r.rated : "—",
                  },
                  { label: "Latency p95", render: ([, r]) => ms(r.p95_ms) },
                  {
                    label: "Tokens / accepted",
                    render: ([, r]) => number(r.tokens_per_accepted),
                  },
                  { label: "Retries", render: ([, r]) => number(r.retries) },
                ]}
              />
              <small>
                Counts use the assigned path, including fallbacks. Held requests
                used the control after an acceptance drop.
              </small>
            </>
          )}
          <Table
            label="model outcomes"
            rows={Object.entries(data.models)}
            empty="No answers."
            columns={[
              { label: "Final model", value: ([name]) => name },
              {
                label: "Completed",
                render: ([, r]) => r.completed + " / " + r.requests,
              },
              {
                label: "Accepted",
                render: ([, r]) =>
                  r.rated ? r.accepted + " / " + r.rated : "—",
              },
              { label: "Latency p95", render: ([, r]) => ms(r.p95_ms) },
              { label: "Tokens", render: ([, r]) => number(r.tokens) },
              { label: "Retries", render: ([, r]) => r.retries },
            ]}
          />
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
            render: (r) =>
              r.accepted == null ? "—" : r.accepted ? "Accepted" : "Rejected",
          },
        ]}
      />
    </>
  );
}

function History({
  ctx,
  name,
  versions,
}: {
  ctx: Context;
  name: string;
  versions: Report["versions"];
}) {
  const restore = useUpdateAlias({ request: ctx.options });
  return (
    <>
      <p>
        Restoring creates a new version of this alias. Policy IDs and restores
        use the current versions of nested aliases. Account permissions and
        token limits still apply.
      </p>
      {versions.map((v, i) => (
        <div key={v.revision} className="alias-version">
          <div className="row">
            <div>
              <strong>
                {i === 0 ? "Current · " : ""}Revision {v.revision}
              </strong>
              <small>
                {v.created ? time(v.created) + " · " : ""}
                {v.policy_id}
              </small>
            </div>
            <div className="actions">
              <Link
                download={name + "-" + v.revision + ".json"}
                href={
                  "data:application/json;charset=utf-8," +
                  encodeURIComponent(JSON.stringify(v.alias, null, 2))
                }
                variant="secondary"
              >
                Export policy
              </Link>
              {i > 0 && (
                <Confirm
                  danger={false}
                  icon={<RotateCcw />}
                  title={"Restore revision " + v.revision + "?"}
                  label="Restore"
                  busy={ctx.busy}
                  action={() =>
                    ctx.run(async () => {
                      await restore.mutateAsync({
                        name,
                        data: { revision: ctx.data.revision, alias: v.alias },
                      });
                      visit("/aliases/" + name);
                    }, "Version restored.")
                  }
                >
                  New requests will use this policy. Review the destinations and
                  evaluation settings before restoring.
                </Confirm>
              )}
            </div>
          </div>
          <details>
            <summary>View configuration</summary>
            <pre>{JSON.stringify(v.alias, null, 2)}</pre>
          </details>
        </div>
      ))}
    </>
  );
}

function ReportView({
  ctx,
  name,
  history,
}: {
  ctx: Context;
  name: string;
  history: boolean;
}) {
  const [days, setDays] = useState(7);
  const { data, isError } = useGetAliasReport(
    name,
    { days },
    { query: poll(30_000) },
  );
  return (
    <section className="panel">
      <div className="record-head">
        <h2>{history ? "Policy versions" : "Alias activity"}</h2>
        <div className="actions">
          <Link
            href={requestLink({
              target: name,
              period: days === 1 ? "24h" : days === 7 ? "7d" : "30d",
            })}
          >
            View requests
          </Link>
          {!history && (
            <Label>
              <Select
                aria-label="Activity period"
                value={days}
                onChange={(e) => setDays(Number(e.target.value))}
              >
                <option value={1}>24 hours</option>
                <option value={7}>7 days</option>
                <option value={30}>30 days</option>
              </Select>
            </Label>
          )}
        </div>
      </div>
      {isError ? (
        <p role="alert">Could not load this report.</p>
      ) : data ? (
        history ? (
          <History ctx={ctx} name={name} versions={data.versions} />
        ) : (
          <MetricsView data={data} />
        )
      ) : (
        <p>Loading report…</p>
      )}
    </section>
  );
}

const tabs = ["Overview", "Evaluate", "Activity", "Versions"] as const;
export function AliasSections({
  ctx,
  name,
  children,
}: {
  ctx: Context;
  name: string;
  children: ReactNode;
}) {
  const alias = ctx.data.aliases[name];
  const canEvaluate = alias.published !== false && alias.enabled !== false;
  const [selected, setPage] = useState<(typeof tabs)[number]>("Overview");
  const page = selected === "Evaluate" && !canEvaluate ? "Overview" : selected;
  return (
    <>
      <nav className="alias-sections" aria-label="Alias details">
        {tabs
          .filter((t) => t !== "Evaluate" || canEvaluate)
          .map((t) => (
            <Button
              key={t}
              type="button"
              variant="quiet"
              aria-current={page === t ? "page" : undefined}
              onClick={() => setPage(t)}
            >
              {t}
            </Button>
          ))}
      </nav>
      {page === "Overview" ? (
        children
      ) : page === "Evaluate" ? (
        <Panel title="Evaluate alias">
          <AliasEvaluation ctx={ctx} name={name} />
        </Panel>
      ) : (
        <ReportView ctx={ctx} name={name} history={page === "Versions"} />
      )}
    </>
  );
}
