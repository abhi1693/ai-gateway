import type {
  BudgetStatus,
  CostControls,
  ProviderUsage,
  UsageWindow,
} from "@/lib/api/generated";
import { accountQuota, workspace } from "./app-data";

const now = Math.floor(Date.now() / 1000);
const owner = workspace().owner;

export function budgets(
  account = false,
  rows: BudgetStatus[] = [],
): CostControls {
  return {
    budgets: rows,
    subjects: {
      ...(account
        ? { account: { "": "All workspaces" } }
        : {
            connection: { direct: "main" },
            alias: { writer: "writer" },
            token: { "notebook-01234": "Notebook" },
          }),
      workspace: { [owner]: account ? "Studio" : "This workspace" },
      model: { "vendor/chat": "vendor/chat", astra: "astra" },
      provider: { openai: "OpenAI", custom: "Custom endpoint" },
    },
    models_by_provider: { openai: ["vendor/chat"] },
  };
}

export function budget(fields: Partial<BudgetStatus> = {}): BudgetStatus {
  return {
    id: "policy-1",
    revision: 11,
    scope: "workspace",
    subject: owner,
    limit_usd: "20.000",
    spent: "6",
    reserved: "2",
    available: "12",
    unresolved: 0,
    mode: "track",
    period: "day",
    period_count: 1,
    start: now - 100,
    reset: now + 86300,
    ...fields,
  };
}

export function windows(
  items: UsageWindow[],
  plan: string | null = "plus_pro",
): ProviderUsage {
  const report = accountQuota(now);
  if (!report.quota) throw new Error("Subscription quota required");
  return { ...report, quota: { ...report.quota, plan, windows: items } };
}
