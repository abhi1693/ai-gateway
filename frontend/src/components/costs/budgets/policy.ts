import type {
  BudgetPolicy,
  BudgetStatus,
  CostControls,
} from "@/lib/api/generated";
import { dimensions } from "@/components/costs/shared";

export type Kind = BudgetPolicy["scope"];

export const kinds: Record<Kind, string> = {
  account: "Account",
  workspace: "Workspace",
  provider: "Provider",
  connection: dimensions.connection,
  model: "Model",
  token: "API token",
  alias: "Alias",
};

export const modes = { track: "Track only", enforce: "Enforce" };

export type Counting = NonNullable<BudgetPolicy["token_counting"]>;

export const countingModes: Record<Counting, string> = {
  estimated: "Estimated",
  accurate: "Accurate",
  adaptive: "Adaptive",
};

export const countingHints: Record<Counting, string> = {
  estimated: "Estimate input tokens locally. No extra provider request.",
  accurate:
    "Ask the provider to count input tokens before each eligible request. This adds latency.",
  adaptive:
    "Ask the provider only when the local estimate would exceed the available budget.",
};

export const tidy = (value: string) =>
  value.replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");

export function label(choices: CostControls, b: BudgetStatus) {
  const key = b.subject ?? "";
  const options = choices.subjects[b.scope];
  return options && Object.hasOwn(options, key)
    ? options[key]
    : key || kinds[b.scope];
}

export type Unit = BudgetPolicy["period"];

export const unitName = (unit: Unit, count: number) =>
  unit + (count === 1 ? "" : "s");

export function resetDate(seconds: number) {
  return new Date(seconds * 1000).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
    timeZoneName: "short",
  });
}
