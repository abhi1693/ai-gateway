"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUpRight, ChevronRight } from "lucide-react";
import {
  getGetAccountCostsQueryOptions,
  getGetWorkspaceCostsQueryOptions,
  getGetAccountBudgetsQueryOptions,
  getGetWorkspaceBudgetsQueryOptions,
  GetAccountCostsGroup,
  type GetAccountCostsParams,
  type Spend,
  type BudgetStatus,
} from "@/lib/api/generated";
import { poll } from "@/lib/api/polling";
import { workspaceId } from "@/lib/navigation";
import { Icon, Link } from "@/ui/atoms";
import type { AccountContext, Context } from "../workspace";
import { number } from "../monitoring/shared";

export type Scope = AccountContext | Context;
export type Filters = GetAccountCostsParams;
export type Group = GetAccountCostsGroup;
export type Section = "summary" | "calls" | "statements";
export const dimensions: Record<Group, string> = {
  workspace: "Workspace",
  provider: "Provider",
  connection: "Provider account",
  model: "Model",
  route: "Route",
  pool: "Pool",
  token: "API token",
  operation: "Operation",
  source: "Source",
  role: "Call role",
  version: "Route version",
  channel: "Channel",
  traffic: "Traffic",
  state: "Pricing status",
  offering: "Offering",
  canonical: "Registry model",
  payer: "Payer",
  creator: "Model creator",
  host: "Upstream host",
};
export const fieldFor = (k: Group) => (k === "workspace" ? "workspace_id" : k);
export const usd = (v: number | string | null | undefined) => {
  if (v == null) return "—";
  const n = Number(v);
  return n.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: Math.abs(n) >= 1 ? 4 : Math.abs(n) >= 0.01 ? 6 : 12,
  });
};
export function hasSpend(s?: Spend): boolean {
  return !!s && (s.priced > 0 || Number(s.known) > 0);
}
export function known(s: Spend) {
  if (!s.metered)
    return s.subscription && !s.local
      ? "Subscription"
      : s.local && !s.subscription
        ? "Local"
        : s.calls
          ? "Unmetered"
          : "No calls";
  return !s.priced && !Number(s.known) ? "Unpriced" : usd(s.known);
}
export const calendar = (n: number) =>
  new Date(n * 1000).toISOString().slice(0, 10);
export const seconds = (day: string) => Date.parse(day + "T00:00:00Z") / 1000;
export const defaultRange = () => {
  const now = Date.now() / 1000;
  return {
    start: seconds(calendar(now - 86400 * 34)),
    end: seconds(calendar(now)) + 86400,
  };
};
export function params(f: Filters, section: Section = "summary") {
  const p = new URLSearchParams({ view: "costs" });
  if (section !== "summary") p.set("section", section);
  for (const [key, value] of Object.entries(f))
    if (value != null && value !== "") p.set(key, String(value));
  return "?" + p.toString();
}
export function costLink(
  filters: Filters = {},
  section: Section = "summary",
  workspace = !!workspaceId(),
) {
  return (
    (workspace ? "/overview" : "/account/activity") + params(filters, section)
  );
}
export function useCosts(workspace: boolean, filters: Filters, enabled = true) {
  const query = workspace
    ? getGetWorkspaceCostsQueryOptions(filters)
    : getGetAccountCostsQueryOptions(filters);
  return useQuery({ ...query, ...poll(15_000), enabled });
}
export function useControls(
  workspace: boolean,
  enabled = true,
  models = false,
) {
  const options = models ? { include_models: true } : undefined;
  const query = workspace
    ? getGetWorkspaceBudgetsQueryOptions(options)
    : getGetAccountBudgetsQueryOptions(options);
  return useQuery({ ...query, ...poll(30_000), enabled });
}
export function useRefreshCosts() {
  const client = useQueryClient();
  return () =>
    client.invalidateQueries({
      predicate: (q) =>
        typeof q.queryKey[0] === "string" &&
        /\/(costs|activity|logs|monitoring)(\/|$)/.test(q.queryKey[0]),
    });
}
export function Warning({ error }: { error: unknown }) {
  if (!error) return null;
  return (
    <p role="alert" className="monitor-alert">
      {error instanceof Error
        ? error.message
        : "Couldn’t refresh costs. Try again."}
    </p>
  );
}
export function matchBudget(b: BudgetStatus, f: Filters, workspace: boolean) {
  if (
    b.period !== "month" ||
    (b.period_count ?? 1) !== 1 ||
    (b.provider && b.provider !== f.provider)
  )
    return false;
  if (b.scope === "account" || b.scope === "workspace") {
    const wholeWorkspace = workspace || !!f.workspace_id;
    return (
      b.scope === (wholeWorkspace ? "workspace" : "account") &&
      (!f.workspace_id || b.subject === f.workspace_id) &&
      !Object.keys(dimensions).some(
        (k) => k !== "traffic" && k !== "workspace" && f[fieldFor(k as Group)],
      )
    );
  }
  return (
    f[b.scope] === b.subject &&
    Object.keys(dimensions).every(
      (k) =>
        k === b.scope ||
        k === "traffic" ||
        (k === "provider" && !!b.provider) ||
        !f[fieldFor(k as Group)],
    )
  );
}
export function Summary({
  filters = {},
  workspace = !!workspaceId(),
  inline = false,
  title = "Costs this month",
  showTop = false,
  limits = true,
}: {
  filters?: Filters;
  workspace?: boolean;
  inline?: boolean;
  title?: string;
  showTop?: boolean;
  limits?: boolean;
}) {
  const q = useCosts(workspace, filters);
  const caps = useControls(workspace, !inline && limits);
  const url = costLink(filters, inline ? "calls" : "summary", workspace);
  const s = q.data?.current;
  if (inline)
    return s && hasSpend(s) ? (
      <Link
        className="cost-inline"
        href={url}
        title={title + " · Known API spend"}
      >
        {title} · {usd(s.known)}
        <Icon icon={ArrowUpRight} />
      </Link>
    ) : null;
  const cap = caps.data?.budgets.find((b) =>
    matchBudget(b, filters, workspace),
  );
  if (!s || (!hasSpend(s) && !Number(s.reserved) && s.internal == null && !cap))
    return null;
  const details = filters.group === "role" || filters.group === "offering";
  const usage = q.data?.groups.filter((g) => hasSpend(g.current)) ?? [];
  const top = usage[0];
  return (
    <section className="account-panel cost-strip" aria-label={title}>
      <header className="usage-heading">
        <h2>{title}</h2>
        <Link href={url}>
          View costs <Icon icon={ChevronRight} />
        </Link>
      </header>
      <dl className="cost-stats">
        {hasSpend(s) && (
          <div>
            <dt>Known API spend</dt>
            <dd>{usd(s.known)}</dd>
          </div>
        )}
        {Number(s.reserved) > 0 && (
          <div>
            <dt>Reserved</dt>
            <dd>{usd(s.reserved)}</dd>
          </div>
        )}
        {s.subscription > 0 && (
          <div>
            <dt>Subscription calls</dt>
            <dd>{number(s.subscription)}</dd>
          </div>
        )}
        {s.local > 0 && (
          <div>
            <dt>Local calls</dt>
            <dd>{number(s.local)}</dd>
          </div>
        )}
        {s.internal != null && (
          <div>
            <dt>Local allocation</dt>
            <dd>{usd(s.internal)}</dd>
          </div>
        )}
        {cap && (
          <div>
            <dt>Monthly budget left</dt>
            <dd>
              {usd(cap.available)} of {usd(cap.limit_usd)}
            </dd>
          </div>
        )}
        {showTop && !details && top && (
          <div>
            <dt>Top {dimensions[filters.group ?? "provider"].toLowerCase()}</dt>
            <dd>{top.name}</dd>
          </div>
        )}
      </dl>
      {details && usage.length > 0 && (
        <dl
          className="cost-stats cost-groups"
          aria-label={
            filters.group === "role" ? "Cost by role" : "Cost by offering"
          }
        >
          {usage.slice(0, 4).map((row) => (
            <div key={row.id}>
              <dt>{row.name}</dt>
              <dd>
                {known(row.current)} · {number(row.current.calls)}{" "}
                {row.current.calls === 1 ? "call" : "calls"}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}
export function ExecutionCost({
  trace,
  job,
  title = "Request cost",
}: {
  trace?: string | null;
  job?: string;
  title?: string;
}) {
  if (!trace && !job) return null;
  return (
    <Summary
      inline
      title={title}
      filters={{
        period: "custom",
        ...defaultRange(),
        ...(trace ? { trace_id: trace } : { job_id: job }),
      }}
    />
  );
}
