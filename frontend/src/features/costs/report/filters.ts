import type {
  BudgetStatus,
  GetAccountCostsPeriod,
  GetAccountCostsGroup,
  GetAccountCostsParams,
} from "@/lib/api/generated";

export type Filters = GetAccountCostsParams;
export type Group = GetAccountCostsGroup;
export type Section = "summary" | "calls" | "statements";

export const windows: Record<GetAccountCostsPeriod, string> = {
  month: "Month to date",
  today: "Today",
  "7d": "Last 7 days",
  "30d": "Last 30 days",
  custom: "Custom dates",
};

export type Update = (patch: Filters, next?: Section) => void;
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

export const accountSections = {
  summary: "Breakdown",
  calls: "Provider calls",
};
export const sections = {
  ...accountSections,
  statements: "Reconcile",
};

export const fieldNames = Object.fromEntries(
  Object.entries(dimensions).map(([k, v]) => [fieldFor(k as Group), v]),
);

export const exact = {
  trace_id: "Trace",
  job_id: "Job",
  chat_id: "Conversation",
  turn_id: "Turn",
};

function selectedGroup(group: string | null, scoped: boolean): Group {
  if (
    group &&
    Object.hasOwn(dimensions, group) &&
    (group !== "workspace" || !scoped)
  )
    return group as Group;
  return scoped ? "provider" : "workspace";
}

function periodFilter(q: URLSearchParams): Filters {
  const period = q.get("period");
  if (!period || !Object.hasOwn(windows, period)) return { period: "month" };
  if (period !== "custom") return { period: period as GetAccountCostsPeriod };
  const start = Number(q.get("start")?.trim() || Number.NaN);
  const end = Number(q.get("end")?.trim() || Number.NaN);
  if (
    Number.isInteger(start) &&
    start >= 0 &&
    Number.isInteger(end) &&
    end > start &&
    end <= 1e11
  )
    return { period, start, end };
  return { period: "month" };
}

function validFilter(key: string, value: string, scoped: boolean) {
  if (value.length > 256 || (scoped && key === "workspace_id")) return false;
  if (key === "traffic") return ["all", "live", "evaluation"].includes(value);
  if (["workspace_id", "trace_id", "job_id"].includes(key))
    return /^[a-f0-9]{32}$/.test(value);
  return true;
}

export function readCostFilters(search: string, scoped: boolean) {
  const q = new URLSearchParams(search);
  const raw = q.get("section") ?? "";
  const section =
    Object.hasOwn(sections, raw) && (scoped || raw !== "statements")
      ? (raw as Section)
      : "summary";
  const f: Filters = {
    group: selectedGroup(q.get("group"), scoped),
    ...periodFilter(q),
  };
  for (const key of [...Object.keys(fieldNames), ...Object.keys(exact)]) {
    const value = q.get(key);
    if (value && validFilter(key, value, scoped))
      Object.assign(f, { [key]: value });
  }
  return { f, section };
}

export function params(f: Filters, section: Section = "summary") {
  const p = new URLSearchParams({ view: "costs" });
  if (section !== "summary") p.set("section", section);
  for (const [key, value] of Object.entries(f))
    if (value != null && value !== "") p.set(key, String(value));
  return "?" + p.toString();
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
