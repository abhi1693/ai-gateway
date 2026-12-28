import { accountId, localPage, workspaceId } from "@/lib/navigation";
import { fieldText } from "@/lib/field-value";
import type { ListAccountLogsParams } from "@/lib/api/generated";

export const list = "/logs";
export const tracePattern = /^[a-f0-9]{32}$/;
export const periods = {
  "1h": "Last hour",
  "24h": "Last 24 hours",
  "7d": "Last 7 days",
  "30d": "Last 30 days",
};

export const outcomes = [
  "completed",
  "recovered",
  "pending",
  "failed",
  "deadline",
  "cancelled",
  "interrupted",
] as const;
export const feedback = ["accepted", "rejected", "unrated"] as const;
export const variants = ["control", "candidate", "held"] as const;
export const checks = ["valid", "invalid", "unchecked"] as const;

// Bookmark only known, bounded fields. Never copy the referring URL or a
// token label into links, redirects, or API requests.
export function filters(
  input: URLSearchParams | FormData,
): ListAccountLogsParams {
  function match(name: string, pattern: RegExp) {
    const v = fieldText(input.get(name)).trim();
    return pattern.test(v) ? v : undefined;
  }
  function choice<T extends string>(name: string, values: readonly T[]) {
    return values.find((value) => value === input.get(name));
  }
  function number(name: string, max: number) {
    const value = match(name, /^\d{1,16}$/);
    if (value && Number(value) <= max) return Number(value);
  }
  const name = /^[a-zA-Z0-9_-]{1,48}$/;
  const stream = choice("stream", ["true", "false"]);
  return {
    period: choice("period", ["1h", "24h", "7d", "30d"] as const) ?? "24h",
    ...(typeof window !== "undefined" && accountId() && !workspaceId()
      ? { workspace_id: match("workspace_id", tracePattern) }
      : {}),
    mode: input.get("mode") === "evaluation" ? "evaluation" : "live",
    target: match("target", /^[a-zA-Z0-9_-]{1,48}\/?$/),
    connection: match("connection", name),
    model: match("model", /^[^\x00-\x1f\x7f]{1,256}$/),
    token_id: match("token_id", /^[a-zA-Z0-9_-]{1,80}$/),
    trace_id: match("trace_id", tracePattern),
    request_id: match("request_id", /^[a-f0-9]{16}$/),
    policy_id: match("policy_id", /^[a-f0-9]{1,64}$/),
    cursor: match("cursor", tracePattern),
    revision: number("revision", Number.MAX_SAFE_INTEGER),
    min_ms: number("min_ms", 86400000),
    stream: stream === undefined ? undefined : stream === "true",
    reason: match("reason", /^[a-zA-Z0-9_-]{1,80}$/),
    variant: choice("variant", variants),
    validation: choice("validation", checks),
    outcome: choice("outcome", outcomes),
    feedback: choice("feedback", feedback),
  };
}
function query(values: ListAccountLogsParams) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value != null && value !== "") params.set(key, String(value));
  }
  if (
    typeof window !== "undefined" &&
    /^\/logs(?:\/|$)/.test(localPage()) &&
    new URLSearchParams(location.search).get("view") === "calls"
  )
    params.set("view", "calls");
  return params.size ? "?" + params.toString() : "";
}
export function requestLink(values: ListAccountLogsParams = {}) {
  return list + query(values);
}
export function traceLink(id: string, values: ListAccountLogsParams = {}) {
  return list + "/" + encodeURIComponent(id) + query(values);
}
