import { price } from "@/components/monitoring/report";
import type { AccountContext, Context } from "@/components/workspace/context";
import type { GetAccountActivityParams, Usage } from "@/lib/api/generated";

export const measures = {
  tokens: "Tokens",
  requests: "Requests",
  estimated_usd: "API spend",
};

export type Measure = keyof typeof measures;

export type Filters = GetAccountActivityParams;

export type Scope = Context | AccountContext;

export const compact = (v: number) =>
  v.toLocaleString(undefined, {
    notation: "compact",
    maximumFractionDigits: 2,
  });

export const format = (m: Measure, n: number | null) => {
  if (n == null) return "—";
  if (m === "estimated_usd") return price(n);
  return compact(n);
};

export function summaryUrl(base: string, filters: Filters, view?: string) {
  const values = new URLSearchParams();
  Object.entries(filters).forEach(([key, value]) => {
    if (value) values.set(key, value);
  });
  if (view && view !== "summary") values.set("view", view);
  return base + "?" + values.toString();
}

export function available(row: Usage, metric: Measure) {
  if (metric === "estimated_usd") return row.estimated_usd != null;
  if (metric === "tokens") return row.reported > 0;
  return row.requests > 0;
}
