"use client";
import { poll } from "@/lib/api/polling";
import { useQuery } from "@tanstack/react-query";
import { useRef, useState, type MouseEvent } from "react";
import { UsageChart } from "@/ui/organisms/usage-chart";
import { ReportFilters, controlsFor, useActivity } from "./report";
import { TraceBody } from "./trace";
import { visit, scopedHref } from "@/lib/navigation";
import { ArrowRight, ArrowLeft, X, SlidersHorizontal } from "lucide-react";
import {
  Button,
  Icon,
  IconButton,
  Input,
  Label,
  Link,
  Select,
} from "@/ui/atoms";
import {
  getListWorkspaceLogsQueryOptions,
  getListAccountLogsQueryOptions,
  useGetAccountTokens,
  type ListAccountLogsParams,
  type LogEntry,
  type Job,
} from "@/lib/api/generated";
import {
  Account,
  Workspace,
  type Context,
  type AccountContext,
} from "../workspace";
import { getConnections } from "../connections";
import { Table } from "../resources";
import {
  checks,
  feedback,
  filters,
  list,
  outcomes,
  requestLink,
  traceLink,
  variants,
} from "./links";
import {
  date,
  label,
  Lookup,
  ms,
  number,
  Problem,
  rating,
  Updated,
  usd,
  Status,
} from "./shared";

function Filters({
  params,
  ctx,
}: {
  params: ListAccountLogsParams;
  ctx: Context | AccountContext;
}) {
  const data = "owner" in ctx.data ? ctx.data : null;
  const allTokens = useGetAccountTokens({ query: { enabled: !data } });
  const tokens = data
    ? data.tokens
    : (allTokens.data ?? [])
        .filter(
          (t) => !params.workspace_id || t.workspace_id === params.workspace_id,
        )
        .map((t) => ({
          ...t,
          name:
            t.name +
            " · " +
            ctx.account.workspaces.find((w) => w.id === t.workspace_id)?.name,
        }));
  const pools = Object.keys(data?.pools ?? {});
  const connections = data ? getConnections(data).map((c) => c.name) : [];
  const targets = [
    ...Object.keys(data?.routes ?? {}).map((k) => "route/" + k),
    ...pools.map((k) => "pool/" + k),
    ...connections.map((k) => "provider/" + k),
  ];
  const extra = [
    "pool",
    "connection",
    "token_id",
    "request_id",
    "trace_id",
    "policy_id",
    "revision",
    "variant",
    "reason",
    "stream",
    "min_ms",
    "validation",
  ] as const;
  // Keep filters for deleted and renamed settings usable during retention.
  function select(
    name: keyof ListAccountLogsParams,
    title: string,
    options: readonly string[],
    text: (key: string) => string = (key) => key,
  ) {
    const value = String(params[name] ?? "");
    return (
      <Label>
        {title}
        <Select name={name} defaultValue={value}>
          <option value="">Any</option>
          {value && !options.includes(value) && (
            <option value={value}>{value} (past)</option>
          )}
          {options.map((key) => (
            <option key={key} value={key}>
              {text(key)}
            </option>
          ))}
        </Select>
      </Label>
    );
  }
  return (
    <search aria-label="Filter requests">
      <form
        method="get"
        action={scopedHref(list)}
        className="monitor-filters"
        onSubmit={(e) => {
          e.preventDefault();
          visit(requestLink(filters(new FormData(e.currentTarget))));
        }}
      >
        <Input type="hidden" name="period" value={params.period} />
        <Input type="hidden" name="mode" value={params.mode} />
        {params.workspace_id && (
          <Input
            type="hidden"
            name="workspace_id"
            value={params.workspace_id}
          />
        )}
        {data ? (
          select("target", "Requested target", targets)
        ) : (
          <Label>
            Requested target
            <Input
              name="target"
              placeholder="route/name"
              defaultValue={params.target ?? ""}
              maxLength={57}
            />
          </Label>
        )}
        <Label>
          Model
          <Input
            name="model"
            autoComplete="off"
            maxLength={256}
            defaultValue={params.model ?? ""}
            placeholder="Exact model ID"
          />
        </Label>
        {select("outcome", "Outcome", outcomes, label)}
        {select("feedback", "App feedback", feedback, label)}
        <details open={extra.some((key) => params[key] != null)}>
          <summary>More filters</summary>
          <div className="monitor-filters">
            {data ? (
              select("connection", "Provider account", connections)
            ) : (
              <Label>
                Provider account
                <Input
                  name="connection"
                  defaultValue={params.connection ?? ""}
                  maxLength={48}
                />
              </Label>
            )}
            {data ? (
              select("pool", "Pool", pools)
            ) : (
              <Label>
                Pool
                <Input
                  name="pool"
                  defaultValue={params.pool ?? ""}
                  maxLength={48}
                />
              </Label>
            )}
            {select(
              "token_id",
              "API token",
              tokens.map((t) => t.id),
              (key) => tokens.find((t) => t.id === key)?.name ?? key,
            )}
            {select("variant", "Variant", variants, label)}
            {select("validation", "Schema attempt", checks, label)}
            {select("stream", "Response", ["true", "false"], (key) =>
              key === "true" ? "Streaming" : "Buffered",
            )}
            <Label>
              Policy ID
              <Input
                name="policy_id"
                pattern="[a-f0-9]{1,64}"
                maxLength={64}
                defaultValue={params.policy_id ?? ""}
              />
            </Label>
            <Label>
              Workspace revision
              <Input
                name="revision"
                type="number"
                min={0}
                max={Number.MAX_SAFE_INTEGER}
                step={1}
                defaultValue={params.revision ?? ""}
              />
            </Label>
            <Label>
              Reason code
              <Input
                name="reason"
                pattern="[a-zA-Z0-9_\-]{1,80}"
                maxLength={80}
                defaultValue={params.reason ?? ""}
                placeholder="schema_mismatch"
              />
            </Label>
            <Label>
              Minimum duration (ms)
              <Input
                name="min_ms"
                type="number"
                min={0}
                max={86400000}
                step={1}
                defaultValue={params.min_ms ?? ""}
              />
            </Label>
            <Label>
              Request ID
              <Input
                name="request_id"
                pattern="[a-f0-9]{16}"
                maxLength={16}
                defaultValue={params.request_id ?? ""}
              />
            </Label>
            <Label>
              Trace ID
              <Input
                name="trace_id"
                pattern="[a-f0-9]{32}"
                maxLength={32}
                defaultValue={params.trace_id ?? ""}
              />
            </Label>
          </div>
        </details>
        <div className="monitor-buttons">
          <Button type="submit" variant="primary">
            Apply filters
          </Button>
          <Link
            href={requestLink({
              workspace_id: params.workspace_id,
              period: params.period,
              mode: params.mode,
            })}
          >
            Clear filters
          </Link>
        </div>
      </form>
    </search>
  );
}
type Scope = Context | AccountContext;
function History({ ctx }: { ctx: Scope }) {
  const params = filters(new URLSearchParams(location.search));
  const scoped = "owner" in ctx.data;
  const q = useQuery({
    ...(scoped
      ? getListWorkspaceLogsQueryOptions(params)
      : getListAccountLogsQueryOptions(params)),
    ...poll(params.cursor ? 30_000 : undefined),
  });
  const [tab, setTab] = useState(() =>
    new URLSearchParams(location.search).get("view") === "calls"
      ? "Provider calls"
      : "Requests",
  );
  function changeView(next: string) {
    const url = new URL(location.href);
    if (next === "Provider calls") url.searchParams.set("view", "calls");
    else url.searchParams.delete("view");
    history.replaceState(null, "", url);
    setTab(next);
  }
  // Keep Previous and Next stable while incoming requests move the live list.
  const [selection, setSelection] = useState<{
    ids: string[];
    index: number;
  } | null>(null);
  const drawer = useRef<HTMLDialogElement>(null);
  const data = q.data;
  const items = data?.items ?? [];
  const index = selection?.index ?? -1;
  const selected = selection?.ids[index];
  const workspace = (j: Job) =>
    ctx.account.workspaces.find((w) => w.id === j.workspace_id)?.name;
  const link = (j: Job) => traceLink(j.trace_id, params);
  function show(event: MouseEvent<HTMLAnchorElement>, j: Job) {
    if (
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.altKey ||
      event.button !== 0
    )
      return;
    event.preventDefault();
    const ids = items.map((item) => item.trace_id);
    setSelection({ ids, index: ids.indexOf(j.trace_id) });
    drawer.current?.showModal();
  }
  function move(step: number) {
    if (selection?.ids[index + step]) {
      setSelection({ ...selection, index: index + step });
      drawer.current?.scrollTo(0, 0);
    }
  }
  const open = (j: Job) => (
    <Link
      href={link(j)}
      onClick={(e) => show(e, j)}
      aria-label={"Open trace " + j.trace_id}
      aria-haspopup="dialog"
    >
      <code>{j.trace_id.slice(0, 8)}</code>
    </Link>
  );
  const target = (j: Job) => (
    <>
      <Link href={link(j)} aria-haspopup="dialog" onClick={(e) => show(e, j)}>
        {j.requested}
      </Link>
      <small>{date(j.created)}</small>
    </>
  );
  const pager = (
    <div className="pager">
      <span>
        {number(items.length)} {items.length === 1 ? "request" : "requests"}{" "}
        shown
      </span>
      {params.cursor && (
        <Link href={requestLink({ ...params, cursor: undefined })}>Newest</Link>
      )}
      {data?.next_cursor && (
        <Link
          variant="secondary"
          href={requestLink({ ...params, cursor: data.next_cursor })}
        >
          Older requests <Icon icon={ArrowRight} />
        </Link>
      )}
    </div>
  );
  const activeFilters = Object.entries(params).filter(
    ([key, value]) =>
      value != null &&
      !["workspace_id", "period", "mode", "cursor"].includes(key),
  ).length;
  const activity = useActivity(scoped, params, activeFilters === 0);
  const summary = activity.data;
  const selectScope = (patch: ListAccountLogsParams) =>
    visit(
      requestLink({
        ...params,
        ...patch,
        cursor: undefined,
        ...("workspace_id" in patch ? { token_id: undefined } : {}),
      }),
    );
  const controls = (
    <ReportFilters
      filters={params}
      workspaces={scoped ? undefined : ctx.account.workspaces}
      update={selectScope}
    />
  );
  return (
    <div className="monitor log-screen">
      <div className="usage-heading">
        <nav aria-label="Log views" className="section-tabs">
          {["Requests", "Provider calls"].map((t) => (
            <Button
              key={t}
              variant="quiet"
              aria-pressed={t === tab}
              onClick={() => changeView(t)}
            >
              {t}
            </Button>
          ))}
        </nav>
        {params.mode === "evaluation" && (
          <Link
            href={requestLink({ ...params, mode: "live", cursor: undefined })}
          >
            Exit evaluations
          </Link>
        )}
        {controls}
      </div>
      <div className="monitor-bar">
        <Lookup params={params} />
        <Updated time={data?.as_of} />
      </div>
      <details className="log-filters" open={activeFilters > 0}>
        <summary>
          <Icon icon={SlidersHorizontal} />
          Filters{activeFilters > 0 ? " (" + activeFilters + ")" : ""}
        </summary>
        <Filters ctx={ctx} params={params} />
      </details>
      {!activeFilters && <Problem error={activity.error} />}
      <Problem error={q.error}>
        <Link href={list}>Latest requests</Link>
      </Problem>
      {q.isPending && <p>Loading requests…</p>}
      {!activeFilters && summary?.current.requests ? (
        <details className="log-trend" open>
          <summary>
            <strong>
              {number(summary.current.requests)} finished requests
            </strong>
            <span>
              {number(summary.current.completed)} completed ·{" "}
              {number(summary.current.calls)} provider calls
            </span>
          </summary>
          <UsageChart
            name="Finished requests"
            {...controlsFor(summary, params)}
            format={number}
            series={[
              {
                label: "Completed",
                values: summary.trend.map((t) => t.completed),
              },
              {
                label: "Other outcomes",
                values: summary.trend.map((t) => t.requests - t.completed),
                color: 7,
              },
            ]}
            showLegend={false}
          />
        </details>
      ) : null}
      {data &&
        (tab === "Requests" ? (
          <Table<LogEntry>
            label="requests"
            rows={items}
            rowId={(j) => j.trace_id}
            pager={pager}
            empty="No matching requests. Try another period or clear the filters."
            columns={[
              { label: "Requested", render: target },
              {
                label: "Model",
                render: (j) => (
                  <>
                    {j.model ?? "—"}
                    <small>
                      {[j.connection, j.effort].filter(Boolean).join(" · ")}
                    </small>
                  </>
                ),
              },
              {
                label: "API token",
                render: (j) => (
                  <>
                    {j.token_label}
                    <small>{!scoped && workspace(j)}</small>
                  </>
                ),
              },
              {
                label: "Est. cost",
                render: (j) =>
                  j.estimated_usd != null ? usd(j.estimated_usd) : "—",
              },
              {
                label: "Tokens",
                render: (j) => (
                  <>
                    {j.tokens == null ? "—" : number(j.tokens)}
                    <small>
                      {j.input_tokens != null && j.output_tokens != null
                        ? number(j.input_tokens) +
                          " in · " +
                          number(j.output_tokens) +
                          " out"
                        : number(j.attempts) + " attempts"}
                    </small>
                  </>
                ),
              },
              {
                label: "Duration",
                render: (j) => (
                  <>
                    {ms(j.duration_ms)}
                    <small>
                      {j.queue_wait_ms != null
                        ? ms(j.queue_wait_ms) + " in queue"
                        : j.streaming
                          ? "Streaming"
                          : j.retries
                            ? number(j.retries) + " retries"
                            : ""}
                    </small>
                  </>
                ),
              },
              {
                label: "Outcome",
                render: (j) => (
                  <>
                    <Status job={j} />
                    <small>
                      {j.provider_status != null &&
                        "Provider HTTP " + j.provider_status + " · "}
                      {j.error ??
                        j.validation ??
                        (j.accepted == null ? null : rating(j))}
                    </small>
                  </>
                ),
              },
              { label: "Trace", rowAction: true, render: open },
            ]}
          />
        ) : (
          <Table
            label="provider calls"
            rows={items.flatMap((j) =>
              j.calls
                .map((call, i) => ({ j, call, i }))
                .filter((row) => row.call.dispatched),
            )}
            rowId={({ j, i }) => j.trace_id + "-" + i}
            pager={pager}
            empty="No provider calls were dispatched for these requests."
            columns={[
              { label: "Requested", render: ({ j }) => target(j) },
              {
                label: "Provider account",
                render: ({ j, call }) => (
                  <>
                    {call.connection ?? "—"}
                    <small>{!scoped && workspace(j)}</small>
                  </>
                ),
              },
              {
                label: "Model",
                render: ({ call }) => (
                  <>
                    {call.reported_model ?? call.model}
                    <small>
                      {label(call.role)} · {number(call.tokens)} tokens
                    </small>
                  </>
                ),
              },
              {
                label: "Est. cost",
                render: ({ call }) =>
                  call.estimated_usd == null ? "—" : usd(call.estimated_usd),
              },
              {
                label: "First token",
                render: ({ call }) => ms(call.first_token_ms),
              },
              { label: "Duration", render: ({ call }) => ms(call.duration_ms) },
              {
                label: "Outcome",
                render: ({ call }) => (
                  <>
                    {call.success == null
                      ? "Unknown"
                      : call.success
                        ? "Succeeded"
                        : "Failed"}
                    <small>
                      {call.provider_status != null &&
                        "HTTP " + call.provider_status}
                    </small>
                  </>
                ),
              },
              { label: "Trace", rowAction: true, render: ({ j }) => open(j) },
            ]}
          />
        ))}
      <small>
        Up to 30 days of admitted requests.{" "}
        {tab === "Provider calls"
          ? "Calls are grouped by matching request. "
          : ""}
        A dash indicates unavailable usage or pricing.
      </small>
      <dialog
        ref={drawer}
        className="log-drawer"
        aria-label="Request details"
        onClose={() => setSelection(null)}
      >
        <header>
          <h2>Request details</h2>
          <div className="actions">
            <IconButton
              icon={ArrowLeft}
              label="Previous request"
              onClick={() => move(-1)}
              disabled={index <= 0}
            />
            <IconButton
              icon={ArrowRight}
              label="Next request"
              onClick={() => move(1)}
              disabled={!selection || index >= selection.ids.length - 1}
            />
            <IconButton
              icon={X}
              label="Close request details"
              onClick={() => drawer.current?.close()}
            />
          </div>
        </header>
        {selected && <TraceBody key={selected} ctx={ctx} selected={selected} />}
      </dialog>
    </div>
  );
}
export function Requests({ account = false }: { account?: boolean }) {
  return account ? (
    <Account title="Logs">{(ctx) => <History ctx={ctx} />}</Account>
  ) : (
    <Workspace title="Logs">{(ctx) => <History ctx={ctx} />}</Workspace>
  );
}
