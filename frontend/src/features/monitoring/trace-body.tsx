"use client";

import { PageHeader } from "@/ui/organisms/page-header";
import { Disclosure } from "@/ui/molecules/disclosure";
import { ExecutionCost } from "@/features/costs/execution-cost";
import { nextPoll, poll } from "@/lib/api/polling";
import { useQuery } from "@tanstack/react-query";
import { workspaceHref } from "@/lib/navigation";
import { Link } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import {
  type Detail,
  type Job,
  getGetWorkspaceLogQueryOptions,
  getGetAccountLogQueryOptions,
} from "@/lib/api/generated";
import type { Context, AccountContext } from "@/features/workspace/context";
import { getConnections, href } from "@/features/providers/connections";
import { filters, requestLink, traceLink, tracePattern } from "./links";
import { date, label, ms, number, rating, usd } from "./format";
import { Problem } from "./problem";
import { Updated } from "./updated";
import { Status } from "./status";
import { DetailList, type DetailItem } from "@/ui/organisms/detail";
import { Timeline } from "./timeline";
import { CallDetail } from "./call-detail";

type TraceContext = Context | AccountContext;

export function TraceBody({
  ctx,
  selected,
}: Readonly<{
  ctx: TraceContext;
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
  const updated = valid && (
    <Updated time={q.dataUpdatedAt / 1000 || undefined} />
  );
  return (
    <>
      {!selected && (
        <PageHeader
          title="Request details"
          parent={["Back to logs", requestLink(params)]}
          action={updated}
        />
      )}
      <div className="monitor request-trace">
        {selected && (
          <div className="monitor-bar">
            <Link href={traceLink(id, params)}>Open full details</Link>
            {updated}
          </div>
        )}
        {!valid && <p role="alert">Invalid trace ID.</p>}
        {valid && q.isPending && (
          <output className="status-block">Loading request…</output>
        )}
        {valid && !q.isPending && <Problem error={q.error} />}
        {q.data && <TraceDetails ctx={ctx} data={q.data} />}
      </div>
    </>
  );
}

function cacheStatus(job: Job) {
  if (!job.cache_status) return null;
  return (
    job.cache_status + (job.cache_reason ? " · " + label(job.cache_reason) : "")
  );
}
function deliveryStatus(job: Job) {
  if (job.sent == null) return "Unknown";
  if (job.sent) return job.queue_wait_ms != null ? "Saved" : "Sent";
  return "Incomplete";
}
function requestMode(job: Job) {
  if (job.queue_wait_ms != null) return "Background job";
  if (job.streaming == null) return "Unknown";
  return job.streaming ? "Streaming" : "Buffered";
}

function deliveryItems(job: Job): DetailItem[] {
  const items: DetailItem[] = [["Response", requestMode(job)]];
  if (job.queue_wait_ms == null) {
    items.push(["HTTP status", job.http_status]);
  } else {
    items.push(
      ["Queue wait", ms(job.queue_wait_ms)],
      ["Worker response", job.http_status],
    );
  }
  items.push(["Execution status", job.status]);
  if (job.provider_status != null)
    items.push(["Provider HTTP status", job.provider_status]);
  items.push(
    ["Final gateway write", deliveryStatus(job)],
    ["Final validation", job.validation ? label(job.validation) : "Unchecked"],
    ["Error", job.error],
  );
  if (job.provider_error?.code)
    items.push(["Provider error", job.provider_error.code]);
  if (job.provider_error?.param)
    items.push(["Parameter", job.provider_error.param]);
  return items;
}

function ProviderCalls({
  ctx,
  data,
}: Readonly<{ ctx: TraceContext; data: Detail }>) {
  if (!data.calls.length) return <p>No provider calls recorded.</p>;
  // The server orders calls by start time. A newly reported earlier call
  // must not inherit an expanded disclosure. Older traces may lack times.
  const occurrences = new Map<string, number>();
  return (
    <ol className="monitor-calls">
      {data.calls.map((item, index) => {
        const identity = JSON.stringify([
          data.job.trace_id,
          item.role,
          item.connection,
          item.model,
          item.target,
          item.start_ms,
        ]);
        const occurrence = (occurrences.get(identity) ?? 0) + 1;
        occurrences.set(identity, occurrence);
        return (
          <CallDetail
            key={identity + ":" + occurrence}
            item={item}
            index={index}
            ctx={ctx}
          />
        );
      })}
    </ol>
  );
}

function Identifier({
  label,
  value,
}: Readonly<{ label: string; value: string }>) {
  return (
    <div role="group" aria-label={label}>
      <span>{label}</span>
      <CopyField inline label={label} value={value} />
    </div>
  );
}

function RequestSummary({ job: j }: Readonly<{ job: Job }>) {
  return (
    <>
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
          {j.cache_status === "HIT" ? "Cached response" : "Shared generation"} ·
          No new provider call · $0.00
        </p>
      ) : (
        <ExecutionCost trace={j.trace_id} />
      )}
      <div className="monitor-ids">
        <Identifier label="Trace ID" value={j.trace_id} />
        {j.request_id && <Identifier label="Request ID" value={j.request_id} />}
        {j.provider_error?.request_id && (
          <Identifier
            label="Provider request ID"
            value={j.provider_error.request_id}
          />
        )}
      </div>
    </>
  );
}

function Decision({
  data,
  workspace,
}: Readonly<{ data: Detail; workspace: boolean }>) {
  const j = data.job;
  return (
    <section>
      <h3>Decision</h3>
      <DetailList
        className="monitor-values"
        omitEmpty
        fallback="Unknown"
        items={[
          ["Strategy", data.strategy ?? (j.policy_id ? "Unknown" : "Direct")],
          [
            "Policy ID",
            j.policy_id ? (
              <Link
                href={requestLink({
                  workspace_id: workspace ? undefined : j.workspace_id,
                  policy_id: j.policy_id,
                  period: "30d",
                  mode: j.evaluation ? "evaluation" : "live",
                })}
              >
                {j.policy_id}
              </Link>
            ) : null,
          ],
          ["Workspace revision", j.revision],
          ["Variant", j.variant],
          ["Task rule", data.task_rule ? "Matched" : null],
          ["Response cache", cacheStatus(j)],
          ["Decision cache", data.decision_cache],
          [
            "Reset decisions",
            data.reset_decisions?.length
              ? data.reset_decisions.map(label).join(", ")
              : null,
          ],
        ]}
      />
    </section>
  );
}

function TraceDetails({
  ctx,
  data,
}: Readonly<{ ctx: TraceContext; data: Detail }>) {
  const workspace = "owner" in ctx.data ? ctx.data : undefined;
  const j = data.job;
  const name = j.requested;
  const owner = ctx.account.workspaces.find((w) => w.id === j.workspace_id);
  const conn = (workspace ? getConnections(workspace) : []).find(
    (c) => c.name === j.connection,
  );
  function targetSettings() {
    if (!workspace) return null;
    if (Object.hasOwn(workspace.aliases, name)) return "/aliases/" + name;
    return name.includes("/") && conn && href(conn);
  }
  const settings = targetSettings();

  return (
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
              <Link href={workspaceHref(owner.id, traceLink(j.trace_id))}>
                {owner.name}
              </Link>{" "}
              ·{" "}
            </>
          )}
          {date(j.created)} · {ms(j.duration_ms)} · {number(j.attempts)}{" "}
          {j.attempts === 1 ? "answer attempt" : "answer attempts"}
          {j.retries > 0 && (
            <>
              {" "}
              · {number(j.retries)} {j.retries === 1 ? "retry" : "retries"}
            </>
          )}
        </p>
        <RequestSummary job={j} />
      </section>
      <Timeline data={data} />
      <section>
        <h2>Provider calls</h2>
        <ProviderCalls ctx={ctx} data={data} />
      </section>
      <section className="trace-facts">
        <h2>Request metadata</h2>
        <div className="monitor-groups">
          <Decision data={data} workspace={!!workspace} />
          <section>
            <h3>Execution</h3>
            <DetailList
              className="monitor-values"
              omitEmpty
              fallback="Unknown"
              items={[
                [
                  "API token",
                  owner ? (
                    <Link
                      href={workspaceHref(owner.id, "/tokens/" + j.token_id)}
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
                ["Effort", j.effort],
                ["Reported tokens", number(j.tokens)],
                ["Known spend", usd(j.estimated_usd)],
              ]}
            />
          </section>
          <section>
            <h3>Delivery</h3>
            <DetailList
              className="monitor-values"
              omitEmpty
              fallback="Unknown"
              items={deliveryItems(j)}
            />
          </section>
          <section>
            <h3>Application</h3>
            <DetailList
              className="monitor-values"
              omitEmpty
              fallback="Unknown"
              items={[
                ["Feedback", rating(j)],
                ["Reason", j.reason],
              ]}
            />
          </section>
        </div>
        <p className="monitor-help">{data.recommendation}</p>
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
  );
}
