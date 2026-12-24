import { useQuery, useQueryClient } from "@tanstack/react-query";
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
import type { AccountContext, Context } from "@/components/workspace/context";

export type Scope = AccountContext | Context;

export type Filters = GetAccountCostsParams;

export type Group = GetAccountCostsGroup;

export type Section = "summary" | "calls" | "statements";

export const amountPattern = "(0|[1-9][0-9]{0,11})(\\.[0-9]{1,12})?";

export const dimensions: Record<Group, string> = {
  workspace: "Workspace",
  provider: "Provider",
  connection: "Provider account",
  model: "Model",
  alias: "Alias",
  token: "API token",
  operation: "Operation",
  source: "Source",
  role: "Call role",
  version: "Alias version",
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
  function precision() {
    if (Math.abs(n) >= 1) return 4;
    return Math.abs(n) >= 0.01 ? 6 : 12;
  }
  return n.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: precision(),
  });
};

export function hasSpend(s?: Spend): boolean {
  return !!s && (s.priced > 0 || Number(s.known) > 0);
}

export function known(s: Spend) {
  function billingSource() {
    if (s.subscription && !s.local) return "Subscription";
    if (s.local && !s.subscription) return "Local";
    return s.calls ? "Unmetered" : "No calls";
  }
  if (!s.metered) return billingSource();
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
