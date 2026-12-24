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

export function tidy(value: string) {
  const point = value.lastIndexOf(".");
  if (point < 0 || /[^0-9]/.test(value.slice(point + 1))) return value;
  let end = value.length;
  while (value[end - 1] === "0") end--;
  return value.slice(0, end === point + 1 ? point : end);
}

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
