"use client";
import { ArrowRight } from "lucide-react";
import { Button, Icon, Input, Label, Link, Select } from "@/ui/atoms";
import {
  useListExecutions,
  getListExecutionsQueryKey,
  type ListExecutionsParams,
  type Job,
} from "@/lib/api/generated";
import { Workspace, type Context } from "../workspace";
import { getConnections } from "../connections";
import { Table } from "../resources";
import {
  checks,
  feedback,
  filters,
  list,
  modes,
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
  Refresh,
  Scope,
  Status,
} from "./shared";

function Filters({
  params,
  ctx,
}: {
  params: ListExecutionsParams;
  ctx: Context;
}) {
  const { data } = ctx;
  const pools = Object.keys(data.pools);
  const connections = getConnections(data).map((c) => c.name);
  const targets = [
    ...Object.keys(data.routes).map((k) => "route/" + k),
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
    name: keyof ListExecutionsParams,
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
        action={list}
        className="monitor-filters"
        onSubmit={(e) => {
          e.preventDefault();
          location.assign(requestLink(filters(new FormData(e.currentTarget))));
        }}
      >
        <Scope value={params} />
        {select("target", "Requested target", targets)}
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
            {select("connection", "Connection", connections)}
            {select("pool", "Pool", pools)}
            {select(
              "token_id",
              "API token",
              data.tokens.map((t) => t.id),
              (key) => data.tokens.find((t) => t.id === key)?.name ?? key,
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
          <Link href={list}>Clear filters</Link>
        </div>
      </form>
    </search>
  );
}
function History({ ctx }: { ctx: Context }) {
  const params = filters(new URLSearchParams(location.search));
  const q = useListExecutions(params, {
    query: {
      queryKey: [...getListExecutionsQueryKey(params), ctx.data.owner],
      retry: 1,
    },
    request: ctx.options,
  });
  const { data } = q;
  const trace = (j: Job) => traceLink(j.trace_id, params);
  return (
    <div className="monitor">
      <div className="monitor-bar">
        <Lookup params={params} />
        <Refresh
          time={data?.as_of}
          busy={q.isFetching}
          refresh={() => void q.refetch()}
        />
      </div>
      <Filters params={params} ctx={ctx} />
      <div className="monitor-title">
        <strong>{modes[params.mode ?? "live"]}</strong>
        <small>Newest first</small>
      </div>
      <Problem error={q.error}>
        <Link href={list}>Latest requests</Link>
      </Problem>
      {q.isPending && <p role="status">Loading requests…</p>}
      {data && (
        <Table
          label="requests"
          rows={data.items}
          empty="No matching requests. Try another period or clear the filters."
          pager={
            <div className="pager">
              <span>{number(data.items.length)} shown</span>
              {params.cursor && (
                <Link href={requestLink({ ...params, cursor: undefined })}>
                  Newest
                </Link>
              )}
              {data.next_cursor && (
                <Link
                  variant="secondary"
                  href={requestLink({ ...params, cursor: data.next_cursor })}
                >
                  Older requests
                  <Icon icon={ArrowRight} />
                </Link>
              )}
            </div>
          }
          columns={[
            {
              label: "Requested",
              render: (j) => (
                <>
                  <Link href={trace(j)}>{j.requested}</Link>
                  <small>{date(j.created)}</small>
                </>
              ),
            },
            {
              label: "Model",
              render: (j) => (
                <>
                  {j.model ?? "Unknown"}
                  <small>
                    {[j.connection, j.effort].filter(Boolean).join(" · ")}
                  </small>
                </>
              ),
            },
            {
              label: "Token",
              render: (j) => (
                <>
                  {j.token_label}
                  <small>
                    {j.revision != null && "v" + j.revision + " "}
                    {j.variant}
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
                      : j.streaming == null
                        ? ""
                        : j.streaming
                          ? "Streaming"
                          : "Buffered"}
                  </small>
                </>
              ),
            },
            {
              label: "Tokens",
              render: (j) => (
                <>
                  {number(j.tokens)}
                  <small>
                    {number(j.attempts)}{" "}
                    {j.attempts === 1 ? "attempt" : "attempts"}
                  </small>
                </>
              ),
            },
            {
              label: "App feedback",
              render: (j) => (
                <>
                  {rating(j)}
                  <small>{j.reason}</small>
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
                    {j.error ?? j.validation}
                  </small>
                </>
              ),
            },
            {
              label: "Trace",
              render: (j) => (
                <Link href={trace(j)} aria-label={"Open trace " + j.trace_id}>
                  <code>{j.trace_id.slice(0, 8)}</code>
                </Link>
              ),
            },
          ]}
        />
      )}
      <small>
        History covers admitted requests for up to 30 days. A request rejected
        before admission can be located in the operator log using X-Request-ID.
      </small>
    </div>
  );
}
export function Requests() {
  return (
    <Workspace title="Monitoring" page="Requests">
      {(ctx) => <History ctx={ctx} />}
    </Workspace>
  );
}
