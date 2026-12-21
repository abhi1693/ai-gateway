import { GetAccountCostsPeriod } from "@/lib/api/generated";
import type { Section, Filters } from "@/components/costs/shared";

export const windows: Record<GetAccountCostsPeriod, string> = {
  month: "Month to date",
  today: "Today",
  "7d": "Last 7 days",
  "30d": "Last 30 days",
  custom: "Custom dates",
};

export type Update = (patch: Filters, next?: Section) => void;
