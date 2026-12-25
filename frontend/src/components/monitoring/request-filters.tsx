"use client";
import { ErrorToast } from "@/ui/organisms/notifications";

import { Disclosure } from "@/ui/molecules/disclosure";
import { useQuery } from "@tanstack/react-query";
import { visit, scopedHref } from "@/lib/navigation";
import { Form, Button, Input, Label, Link } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import {
  getGetAccountLogChoicesQueryOptions,
  getGetWorkspaceLogChoicesQueryOptions,
  useGetAccountTokens,
  type ListAccountLogsParams,
} from "@/lib/api/generated";
import type { Context, AccountContext } from "@/components/workspace/context";
import {
  checks,
  feedback,
  filters,
  list,
  outcomes,
  requestLink,
  variants,
} from "./links";
import { label } from "./format";

export function RequestFilters({
  open,
  params,
  ctx,
}: Readonly<{
  open: boolean;
  params: ListAccountLogsParams;
  ctx: Context | AccountContext;
}>) {
  const data = "owner" in ctx.data ? ctx.data : null;
  const allTokens = useGetAccountTokens({ query: { enabled: open && !data } });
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
  const { period, mode, workspace_id } = params;
  const choices = useQuery({
    ...(data
      ? getGetWorkspaceLogChoicesQueryOptions({ period, mode })
      : getGetAccountLogChoicesQueryOptions({ period, mode, workspace_id })),
    enabled: open,
    staleTime: 30_000,
  });
  const { targets = [], connections = [], models = [] } = choices.data ?? {};
  const extra = [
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
            <option key={value} value={value} disabled>
              {value}
              {choices.isSuccess ? " (unavailable)" : ""}
            </option>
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
      <Form
        method="get"
        action={scopedHref(list)}
        className="monitor-filters"
        onSubmit={(values) => {
          visit(requestLink(filters(values)));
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
        {select("target", "Requested target", targets, (name) =>
          name.endsWith("/")
            ? name.slice(0, -1) + " · Provider account"
            : name + " · Alias",
        )}
        {select("model", "Model", models)}
        {choices.isError && (
          <ErrorToast message="Couldn’t load log filters. Reopen the filters to try again." />
        )}
        {select("outcome", "Outcome", outcomes, label)}
        {select("feedback", "App feedback", feedback, label)}
        <Disclosure
          open={extra.some((key) => params[key] != null)}
          summary="More filters"
        >
          <div className="monitor-filters">
            {select("connection", "Provider account", connections)}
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
        </Disclosure>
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
      </Form>
    </search>
  );
}
