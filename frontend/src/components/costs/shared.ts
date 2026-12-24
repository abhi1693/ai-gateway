import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  getGetAccountCostsQueryOptions,
  getGetWorkspaceCostsQueryOptions,
  getGetAccountBudgetsQueryOptions,
  getGetWorkspaceBudgetsQueryOptions,
} from "@/lib/api/generated";
import { poll } from "@/lib/api/polling";
import { workspaceId } from "@/lib/navigation";
import type { AccountContext, Context } from "@/components/workspace/context";

export type Scope = AccountContext | Context;

export const amountPattern = String.raw`(0|[1-9][0-9]{0,11})(\.[0-9]{1,12})?`;

export { usd, known, hasSpend } from "./spend";
export {
  dimensions,
  fieldFor,
  matchBudget,
  params,
  type Group,
  type Filters,
  type Section,
} from "./report/filters";
import { params, type Filters, type Section } from "./report/filters";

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
