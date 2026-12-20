"use client";
import { ExecutionCost } from "../costs/shared";
import { nextPoll, poll } from "@/lib/api/polling";
import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { workspaceHref } from "@/lib/navigation";
import { Link } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import {
  getGetWorkspaceLogQueryOptions,
  getGetAccountLogQueryOptions,
  type Call,
  type Detail,
} from "@/lib/api/generated";
import {
  Account,
  Workspace,
  type Context,
  type AccountContext,
} from "../workspace";
import { getConnections, href } from "../connections";
import { modelKey } from "../model-link";
import { filters, requestLink, traceLink, tracePattern } from "./links";
import {
  date,
  label,
  ms,
  number,
  Problem,
  rating,
  Updated,
  Status,
  usd,
} from "./shared";

function Values({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="monitor-values">
      {rows.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value ?? "Unknown"}</dd>
        </div>
      ))}
    </dl>
  );
}
function Timeline({ data }: { data: Detail }) {
  const steps = [
    ...data.phases.map((p) => ({ ...p, caption: label(p.name), call: false })),
    ...data.calls.flatMap((c, i) =>
      c.start_ms != null && c.duration_ms != null && c.dispatched
        ? [
            {
              start_ms: c.start_ms,
              duration_ms: c.duration_ms,
              caption: i + 1 + ". " + label(c.role) + " · " + c.model,
              call: true,
            },
          ]
        : [],
    ),
  ].sort((a, b) => a.start_ms - b.start_ms);
  const end = Math.max(
    1,
    data.job.duration_ms ?? 0,
    ...steps.map((s) => s.start_ms + s.duration_ms),
  );
  return (
    <section>
      <h2>Timeline</h2>
      <p className="monitor-help">
        Start times are relative to arrival. Provider calls sit inside gateway
        phases, so durations can overlap. First client output{" "}
        {ms(data.first_output_ms)}.
      </p>
      {steps.length ? (
        <table aria-label="Request timeline" className="monitor-timeline">
          <thead>
            <tr>
              <th scope="col">Step</th>
              <th scope="col">Start</th>
              <th scope="col">Duration</th>
              <th scope="col">0 – {ms(end)}</th>
            </tr>
          </thead>
          <tbody>
            {steps.map((s, i) => (
              <tr key={i} className={s.call ? "provider-step" : ""}>
                <th scope="row">{s.caption}</th>
                <td>{ms(s.start_ms)}</td>
                <td>{ms(s.duration_ms)}</td>
                <td>
                  <div aria-hidden>
                    <span
                      style={{
                        insetInlineStart:
                          Math.min(99.6, (100 * s.start_ms) / end) + "%",
                        width: (100 * s.duration_ms) / end + "%",
                      }}
                    />
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p>Timing data is unavailable for this execution.</p>
      )}
    </section>
  );
}
function CallDetail({
  item: c,
  index,
  ctx,
}: {
  item: Call;
  index: number;
  ctx: Context | AccountContext;
}) {
  const connection = ("owner" in ctx.data ? getConnections(ctx.data) : []).find(
    (x) => x.name === c.connection,
  );
  const check = c.validation
    ? label(c.validation)
    : c.schema_valid == null
      ? "Unchecked"
      : c.schema_valid
        ? "Valid"
        : "Invalid";
  return (
    <li>
      <div className="monitor-call">
        <strong>
          {index + 1}. {label(c.role)}
        </strong>
        <div>
          {connection ? (
            <Link href={"/models/" + modelKey(connection.name, c.model)}>
              {c.model}
            </Link>
          ) : (
            c.model
          )}
          <small>
            {connection ? (
              <Link href={href(connection)}>{c.connection}</Link>
            ) : (
              (c.connection ?? "Unknown provider account")
            )}
            {c.effort && " · " + c.effort}
            {c.model_id && (
              <>
                {" "}
                ·{" "}
                <Link
                  href={
                    ("owner" in ctx.data
                      ? "/models/catalog/"
                      : "/account/models/") + c.model_id
                  }
                >
                  Model specifications
                </Link>
              </>
            )}
            {c.provider_id && (
              <>
                {" "}
                ·{" "}
                <Link
                  href={
                    ("owner" in ctx.data
                      ? "/providers/"
                      : "/account/providers/") + c.provider_id
                  }
                >
                  Provider
                </Link>
              </>
            )}
          </small>
        </div>
        <div>
          {!c.dispatched
            ? "Skipped"
            : c.success == null
              ? "Unknown"
              : c.success
                ? "Succeeded"
                : "Failed"}
          {c.generated_images != null && c.generated_images > 0 && (
            <small>
              {number(c.generated_images)}{" "}
              {c.generated_images === 1 ? "image" : "images"} generated
            </small>
          )}
          {c.provider_status != null && (
            <small>Provider HTTP {c.provider_status}</small>
          )}
          {c.status != null && c.status !== c.provider_status && (
            <small>Gateway status {c.status}</small>
          )}
        </div>
        <div>
          {c.role === "answer" ? check : "—"}
          <small>Validation</small>
        </div>
        <div>
          {ms(c.duration_ms)}
          <small>First token {ms(c.first_token_ms)}</small>
        </div>
        <div>
          {number(c.tokens)} tokens
          {c.estimated_usd != null && (
            <small>{usd(c.estimated_usd)} known spend</small>
          )}
        </div>
      </div>
      <details>
        <summary>Call details</summary>
        <div className="monitor-groups">
          <Values
            rows={[
              ["Target", c.target],
              ["Reported model", c.reported_model],
              ["Web operations", number(c.web_operations)],
              ["Completed searches", number(c.searches)],
            ]}
          />
          <Values
            rows={[
              ["Input tokens", number(c.input_tokens)],
              ["Output tokens", number(c.output_tokens)],
              ["Cached input", number(c.cached_tokens)],
              ["Reasoning", number(c.reasoning_tokens)],
            ]}
          />
        </div>
      </details>
    </li>
  );
}
export function TraceBody({
  ctx,
  selected,
}: {
  ctx: Context | AccountContext;
  selected?: string;
}) {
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
  const [kind, name] = j?.requested.split("/") ?? [];
  const owner = ctx.account.workspaces.find((w) => w.id === j?.workspace_id);
  const conn = (workspace ? getConnections(workspace) : []).find(
    (c) => c.name === j?.connection,
  );
  const settings =
    kind === "route" && workspace && Object.hasOwn(workspace.routes, name)
      ? "/routes/" + name
      : kind === "pool" && workspace && Object.hasOwn(workspace.pools, name)
        ? "/pools/" + name
        : kind === "provider" && conn
          ? href(conn)
          : null;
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
            <ExecutionCost trace={j.trace_id} />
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
                <Values
                  rows={[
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
                <Values
                  rows={[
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
                <Values
                  rows={[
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
                <Values
                  rows={[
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
          <details className="trace-metadata">
            <summary>View JSON</summary>
            <small>
              Diagnostic fields only. Prompts, output, files and credentials are
              excluded.
            </small>
            <CopyField
              label="Trace metadata"
              multiline
              value={JSON.stringify(data, null, 2)}
            />
          </details>
        </>
      )}
    </div>
  );
}
export function Trace({ account = false }: { account?: boolean }) {
  return account ? (
    <Account title="Logs" page="Request details">
      {(ctx) => <TraceBody ctx={ctx} />}
    </Account>
  ) : (
    <Workspace title="Logs" page="Request details">
      {(ctx) => <TraceBody ctx={ctx} />}
    </Workspace>
  );
}
