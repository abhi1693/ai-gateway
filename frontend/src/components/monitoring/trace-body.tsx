"use client";

import { Disclosure } from "@/ui/molecules/disclosure";
import { ExecutionCost } from "@/components/costs/execution-cost";
import { nextPoll, poll } from "@/lib/api/polling";
import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { workspaceHref } from "@/lib/navigation";
import { Link } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import {
  getGetWorkspaceLogQueryOptions,
  getGetAccountLogQueryOptions,
} from "@/lib/api/generated";
import type { Context, AccountContext } from "@/components/workspace/context";
import { getConnections, href } from "@/components/providers/connections";
import { filters, requestLink, traceLink, tracePattern } from "./links";
import { date, label, ms, number, rating, usd } from "./format";
import { Problem } from "./problem";
import { Updated } from "./updated";
import { Status } from "./status";
import { DetailList } from "@/ui/templates/detail";
import { Timeline } from "./timeline";
import { CallDetail } from "./call-detail";

export function TraceBody({
  ctx,
  selected,
}: Readonly<{
  ctx: Context | AccountContext;
  selected?: string;
}>) {
  const params = filters(new URLSearchParams(location.search));
  const id = selected ?? location.pathname.split("/").at(-1) ?? "";
  const valid = tracePattern.test(id);
  const workspace = "owner" in ctx.data ? ctx.data : undefined;
  const q = useQuery({
    ...(workspace
      ? getGetWorkspaceLogQueryOptions(id)
      : getGetAccountLogQueryOptions(id, {
          workspace_id: params.workspace_id,
        })),
    enabled: valid,
    ...poll(),
    refetchInterval: ({ state }) =>
      nextPoll(
        state.error,
        state.data?.job.outcome === "pending" ? 5000 : 30_000,
      ),
  });
  const data = q.data;
  const j = data?.job;
  const name = j?.requested;
  const owner = ctx.account.workspaces.find((w) => w.id === j?.workspace_id);
  const conn = (workspace ? getConnections(workspace) : []).find(
    (c) => c.name === j?.connection,
  );
  let settings;
  if (name && workspace && Object.hasOwn(workspace.aliases, name))
    settings = "/aliases/" + name;
  else if (name?.includes("/") && conn) settings = href(conn);
  else settings = null;
  return (
    <div className="monitor">
      <div className="monitor-bar">
        {selected ? (
          <Link href={traceLink(id, params)}>Open full details</Link>
        ) : (
          <Link href={requestLink(params)}>Back to logs</Link>
        )}
        {valid && <Updated time={q.dataUpdatedAt / 1000 || undefined} />}
      </div>
      {!valid ? (
        <p role="alert">Invalid trace ID.</p>
      ) : q.isPending ? (
        <p role="status">Loading request…</p>
      ) : (
        <Problem error={q.error} />
      )}
      {data && j && (
        <>
          <section>
            <div className="monitor-title">
              <h2>
                {settings ? (
                  <Link href={settings}>{j.requested}</Link>
                ) : (
                  j.requested
                )}
              </h2>
              <Status job={j} />
              {j.evaluation && <strong>Evaluation</strong>}
            </div>
            <p className="monitor-help">
              {!workspace && owner && (
                <>
                  <Link href={workspaceHref(owner.id, traceLink(id))}>
                    {owner.name}
                  </Link>{" "}
                  ·{" "}
                </>
              )}
              {date(j.created)} · {ms(j.duration_ms)} · {number(j.attempts)}{" "}
              {j.attempts === 1 ? "answer attempt" : "answer attempts"} ·{" "}
              {number(j.retries)} {j.retries === 1 ? "retry" : "retries"}
            </p>
            {j.failover?.used_fallback && (
              <p className="monitor-help">
                {j.failover.session_hit && !j.failover.switches
                  ? "Kept on fallback"
                  : "Fallback used"}
                {!!j.failover.reasons.length &&
                  " · " + j.failover.reasons.map(label).join(", ")}
                {!!j.failover.switches &&
                  " · " +
                    ms(j.failover.extra_ms) +
                    " before switching · Failed attempt cost " +
                    usd(j.failover.extra_usd)}
              </p>
            )}
            {j.cache_status === "HIT" || j.cache_status === "COALESCED" ? (
              <p className="monitor-help">
                {j.cache_status === "HIT"
                  ? "Cached response"
                  : "Shared generation"}{" "}
                · No new provider call · $0.00
              </p>
            ) : (
              <ExecutionCost trace={j.trace_id} />
            )}
            <div className="monitor-ids">
              <CopyField label="Trace ID" value={j.trace_id} />
              {j.request_id && (
                <CopyField label="Request ID" value={j.request_id} />
              )}
              {j.provider_error?.request_id && (
                <CopyField
                  label="Provider request ID"
                  value={j.provider_error.request_id}
                />
              )}
            </div>
          </section>
          <Timeline data={data} />
          <section>
            <h2>Provider calls</h2>
            {data.calls.length ? (
              <ol className="monitor-calls">
                {data.calls.map((c, i) => (
                  <CallDetail key={i} item={c} index={i} ctx={ctx} />
                ))}
              </ol>
            ) : (
              <p>No provider calls recorded.</p>
            )}
          </section>
          <section>
            <h2>Request metadata</h2>
            <div className="monitor-groups">
              <section>
                <h3>Decision</h3>
                <DetailList
                  className="monitor-values"
                  fallback="Unknown"
                  items={[
                    [
                      "Strategy",
                      data.strategy ?? (j.policy_id ? "Unknown" : "Direct"),
                    ],
                    [
                      "Policy ID",
                      j.policy_id ? (
                        <Link
                          href={requestLink({
                            workspace_id: workspace
                              ? undefined
                              : j.workspace_id,
                            policy_id: j.policy_id,
                            period: "30d",
                            mode: j.evaluation ? "evaluation" : "live",
                          })}
                        >
                          {j.policy_id}
                        </Link>
                      ) : (
                        "—"
                      ),
                    ],
                    ["Workspace revision", j.revision ?? "—"],
                    ["Variant", j.variant ?? "—"],
                    ["Task rule", data.task_rule ? "Matched" : "—"],
                    [
                      "Response cache",
                      j.cache_status
                        ? j.cache_status +
                          (j.cache_reason ? " · " + label(j.cache_reason) : "")
                        : "—",
                    ],
                    ["Decision cache", data.decision_cache ?? "—"],
                    [
                      "Reset decisions",
                      data.reset_decisions?.length
                        ? data.reset_decisions.map(label).join(", ")
                        : "—",
                    ],
                  ]}
                />
              </section>
              <section>
                <h3>Execution</h3>
                <DetailList
                  className="monitor-values"
                  fallback="Unknown"
                  items={[
                    [
                      "API token",
                      owner ? (
                        <Link
                          href={workspaceHref(
                            owner.id,
                            "/tokens/" + j.token_id,
                          )}
                        >
                          {j.token_label}
                        </Link>
                      ) : (
                        j.token_label
                      ),
                    ],
                    [
                      "Provider account",
                      conn ? (
                        <Link href={href(conn)}>{j.connection}</Link>
                      ) : (
                        j.connection
                      ),
                    ],
                    ["Model", j.model],
                    ["Effort", j.effort ?? "—"],
                    ["Reported tokens", number(j.tokens)],
                    ["Known spend", usd(j.estimated_usd)],
                  ]}
                />
              </section>
              <section>
                <h3>Delivery</h3>
                <DetailList
                  className="monitor-values"
                  fallback="Unknown"
                  items={[
                    [
                      "Response",
                      j.queue_wait_ms != null
                        ? "Background job"
                        : j.streaming == null
                          ? "Unknown"
                          : j.streaming
                            ? "Streaming"
                            : "Buffered",
                    ],
                    ...(j.queue_wait_ms != null
                      ? [
                          ["Queue wait", ms(j.queue_wait_ms)] as [
                            string,
                            ReactNode,
                          ],
                        ]
                      : []),
                    [
                      j.queue_wait_ms != null
                        ? "Worker response"
                        : "HTTP status",
                      j.http_status,
                    ],
                    ["Execution status", j.status],
                    ...(j.provider_status != null
                      ? [
                          ["Provider HTTP status", j.provider_status] as [
                            string,
                            ReactNode,
                          ],
                        ]
                      : []),
                    [
                      "Final gateway write",
                      j.sent == null
                        ? "Unknown"
                        : j.sent
                          ? j.queue_wait_ms != null
                            ? "Saved"
                            : "Sent"
                          : "Incomplete",
                    ],
                    [
                      "Final validation",
                      j.validation ? label(j.validation) : "Unchecked",
                    ],
                    ["Error", j.error ?? "—"],
                    ...(j.provider_error?.code
                      ? [
                          ["Provider error", j.provider_error.code] as [
                            string,
                            ReactNode,
                          ],
                        ]
                      : []),
                    ...(j.provider_error?.param
                      ? [
                          ["Parameter", j.provider_error.param] as [
                            string,
                            ReactNode,
                          ],
                        ]
                      : []),
                  ]}
                />
              </section>
              <section>
                <h3>Application</h3>
                <DetailList
                  className="monitor-values"
                  fallback="Unknown"
                  items={[
                    ["Feedback", rating(j)],
                    ["Reason", j.reason ?? "—"],
                  ]}
                />
                <p className="monitor-help">
                  A final gateway write can be confirmed before a caller
                  validates or accepts an answer.
                </p>
              </section>
            </div>
            <p className="monitor-note">{data.recommendation}</p>
          </section>
          <Disclosure className="trace-metadata" summary="View JSON">
            <small>
              Diagnostic fields only. Prompts, output, files and credentials are
              excluded.
            </small>
            <CopyField
              label="Trace metadata"
              multiline
              value={JSON.stringify(data, null, 2)}
            />
          </Disclosure>
        </>
      )}
    </div>
  );
}
