"use client";

import { Segments } from "@/ui/molecules/segments";
import { Dialog } from "@/ui/organisms/dialog";
import { Disclosure } from "@/ui/molecules/disclosure";
import { PagerLayout } from "@/ui/molecules/pager-layout";
import { poll } from "@/lib/api/polling";
import { useQuery } from "@tanstack/react-query";
import { useRef, useState, type MouseEvent } from "react";
import { UsageChart } from "@/ui/organisms/usage-chart";
import { ReportFilters } from "./report-filters";
import { controlsFor, useActivity } from "./report";
import { TraceBody } from "./trace-body";
import { visit } from "@/lib/navigation";
import { ArrowRight, ArrowLeft, X, SlidersHorizontal } from "lucide-react";
import { Icon, Link } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";
import {
  getListWorkspaceLogsQueryOptions,
  getListAccountLogsQueryOptions,
  type ListAccountLogsParams,
  type LogEntry,
  type Job,
} from "@/lib/api/generated";
import type { Context, AccountContext } from "@/components/workspace/context";
import { Table } from "@/ui/organisms/table";
import { filters, list, requestLink, traceLink } from "./links";
import { date, label, ms, number, rating, usd } from "./format";
import { Lookup } from "./lookup";
import { Problem } from "./problem";
import { Updated } from "./updated";
import { Status } from "./status";
import { RequestFilters } from "./request-filters";

type Scope = Context | AccountContext;

export function RequestHistory({ ctx }: Readonly<{ ctx: Scope }>) {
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
      {(j.cache_status === "HIT" || j.cache_status === "COALESCED") && (
        <small>
          {j.cache_status === "HIT" ? "Cached response" : "Shared generation"}
        </small>
      )}
    </>
  );
  const pager = (
    <PagerLayout
      summary={`${number(items.length)} ${items.length === 1 ? "request" : "requests"} shown`}
    >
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
    </PagerLayout>
  );
  const activeFilters = Object.entries(params).filter(
    ([key, value]) =>
      value != null &&
      !["workspace_id", "period", "mode", "cursor"].includes(key),
  ).length;
  const [filtersOpen, setFiltersOpen] = useState(activeFilters > 0);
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
        <Segments
          variant="tabs"
          label="Log views"
          options={{ Requests: "Requests", "Provider calls": "Provider calls" }}
          selected={tab}
          onChange={changeView}
        />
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
      <Disclosure
        className="log-filters"
        open={filtersOpen}
        onToggle={(e) => setFiltersOpen(e.currentTarget.open)}
        summary={
          <>
            <Icon icon={SlidersHorizontal} />
            Filters{activeFilters > 0 ? " (" + activeFilters + ")" : ""}
          </>
        }
      >
        <RequestFilters open={filtersOpen} ctx={ctx} params={params} />
      </Disclosure>
      {!activeFilters && <Problem error={activity.error} />}
      <Problem error={q.error}>
        <Link href={list}>Latest requests</Link>
      </Problem>
      {q.isPending && <p>Loading requests…</p>}
      {!activeFilters && summary?.current.requests ? (
        <Disclosure
          className="log-trend"
          open
          summary={
            <>
              <strong>
                {number(summary.current.requests)} finished requests
              </strong>
              <span>
                {number(summary.current.completed)} completed ·{" "}
                {number(summary.current.calls)} provider calls
              </span>
            </>
          }
        >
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
        </Disclosure>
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
                label: "Known spend",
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
                render: (j) => {
                  function queueLabel() {
                    if (j.queue_wait_ms != null)
                      return ms(j.queue_wait_ms) + " in queue";
                    if (j.streaming) return "Streaming";
                    return j.retries ? number(j.retries) + " retries" : "";
                  }
                  return (
                    <>
                      {ms(j.duration_ms)}
                      <small>{queueLabel()}</small>
                    </>
                  );
                },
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
                label: "Known spend",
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
                render: ({ call }) => {
                  function callStatus() {
                    if (call.success == null) return "Unknown";
                    return call.success ? "Succeeded" : "Failed";
                  }
                  return (
                    <>
                      {callStatus()}
                      <small>
                        {call.provider_status != null &&
                          "HTTP " + call.provider_status}
                      </small>
                    </>
                  );
                },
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
      {selection && (
        <Dialog
          dialogRef={drawer}
          className="log-drawer"
          label="Request details"
          onDismiss={() => setSelection(null)}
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
                disabled={index >= selection.ids.length - 1}
              />
              <IconButton
                icon={X}
                label="Close request details"
                onClick={() => setSelection(null)}
              />
            </div>
          </header>
          {selected && (
            <TraceBody key={selected} ctx={ctx} selected={selected} />
          )}
        </Dialog>
      )}
    </div>
  );
}
