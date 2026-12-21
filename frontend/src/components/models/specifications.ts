import type { Insight } from "@/lib/api/generated";

export function display(value?: number | boolean | null, unit = "") {
  if (value == null) return "—";
  if (typeof value === "boolean") return value ? "Supported" : "Unsupported";
  return value.toLocaleString(undefined, { maximumFractionDigits: 2 }) + unit;
}

export function usd(value?: number | boolean) {
  return typeof value === "number"
    ? "$" + value.toLocaleString("en-US", { maximumFractionDigits: 10 })
    : "—";
}

export function price(info?: Insight) {
  if (info?.subscription) return "Subscription";
  if (!info) return "—";
  if (
    info.values.request_usd &&
    info.values.input_usd === 0 &&
    info.values.output_usd === 0
  )
    return usd(info.values.request_usd) + " / request";
  if (info.values.input_usd == null && info.values.output_usd == null)
    return info.public_prices ? "Tiered" : "—";
  return usd(info.values.input_usd) + " / " + usd(info.values.output_usd);
}

export const fields = {
  context: "Context tokens",
  input: "Max input tokens",
  output: "Max output tokens",
  input_usd: "Input / 1M",
  output_usd: "Output / 1M",
  cache_read_usd: "Cache read / 1M",
  cache_write_usd: "Cache write / 1M",
  request_usd: "Request fee",
  structured_outputs: "Structured output",
  web_search: "Web search",
  reasoning: "Reasoning",
  streaming: "Streaming",
  intelligence_index: "Intelligence index",
  coding_agent_index: "Coding agent index",
  decision_index: "Decision index",
};
