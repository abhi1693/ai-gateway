import type { Model } from "@/features/models/workspace-models";
import { Badge } from "@/ui/atoms";
import type { Column } from "@/ui/organisms/table";
import type { Insight } from "@/lib/api/generated";
import { display, price, usd } from "./specifications";

export const modelLimit = (model: Model) =>
  model.info?.values.context ?? model.info?.values.input;

export const contextColumn: Column<Model> = {
  label: "Context / input",
  value: (m) => Number(modelLimit(m) ?? -1),
  render: (m) => display(modelLimit(m)),
};

const access = (model: Model) => (model.enabled ? "Enabled" : "Disabled");

export const accessColumn: Column<Model> = {
  label: "Access",
  value: access,
  render: (m) => <Badge muted={!m.enabled}>{access(m)}</Badge>,
};

function tokenRate(info: Insight | undefined, direction: "input" | "output") {
  if (!info) return "Unknown";
  if (info.subscription) return "Subscription";
  const { values, sources, stale } = info;
  const key = direction === "input" ? "input_usd" : "output_usd";
  if (stale.includes(sources[key])) return "Stale";
  if (values.request_usd && values.input_usd === 0 && values.output_usd === 0) {
    if (stale.includes(sources.request_usd)) return "Stale";
    return direction === "input" ? price(info) : "—";
  }
  if (typeof values[key] === "number") return usd(values[key]);
  const rates = [
    ...(info.overrides.rates ?? []),
    ...(info.public_prices?.rates ?? []),
  ];
  return rates.some(
    (r) =>
      r.direction === direction &&
      (r.unit ?? "token") === "token" &&
      (r.medium ?? "text") === "text",
  )
    ? "Tiered"
    : "Unknown";
}

export function rateColumn(direction: "input" | "output"): Column<Model> {
  return {
    label: direction === "input" ? "Input / 1M" : "Output / 1M",
    render: ({ info }) => tokenRate(info, direction),
  };
}
