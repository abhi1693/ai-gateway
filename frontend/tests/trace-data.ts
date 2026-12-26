import type {
  Call,
  Detail,
  Job,
  FailoverSummary,
  AccountToken,
  Jobs,
  LogChoices,
} from "@/lib/api/generated";
import { workspace } from "./app-data";

export const trace = "b".repeat(32);

export function call(fields: Partial<Call> = {}): Call {
  return {
    alias_path: [],
    connection: "personal",
    model: "astra",
    role: "answer",
    target: "personal/astra",
    dispatched: true,
    start_ms: 30,
    duration_ms: null,
    first_token_ms: null,
    generated_images: null,
    estimated_usd: null,
    cached_tokens: null,
    input_tokens: null,
    output_tokens: null,
    reasoning_tokens: null,
    tokens: null,
    provider_status: null,
    status: null,
    reported_model: null,
    effort: null,
    success: null,
    validation: null,
    schema_valid: null,
    searches: 0,
    web_operations: 0,
    ...fields,
  };
}

export function failover(
  fields: Partial<FailoverSummary> = {},
): FailoverSummary {
  return {
    extra_ms: 0,
    extra_usd: null,
    primary_attempted: false,
    primary_failed: false,
    reasons: [],
    session_hit: true,
    switches: 0,
    used_fallback: true,
    ...fields,
  };
}

export function detail(fields: Partial<Job> = {}, calls: Call[] = []): Detail {
  const job: Job = {
    workspace_id: workspace().owner,
    trace_id: trace,
    created: Math.floor(Date.now() / 1000),
    outcome: "pending",
    requested: "personal/astra",
    model: "astra",
    connection: "personal",
    evaluation: false,
    token_id: "notebook",
    token_label: "Analyst token",
    attempts: calls.filter((c) => c.role === "answer").length,
    retries: 0,
    accepted: null,
    sent: null,
    streaming: null,
    revision: null,
    policy_id: null,
    variant: null,
    reason: null,
    validation: null,
    request_id: null,
    error: null,
    estimated_usd: null,
    duration_ms: null,
    queue_wait_ms: null,
    http_status: null,
    provider_status: null,
    status: null,
    input_tokens: null,
    output_tokens: null,
    tokens: null,
    effort: null,
    ...fields,
  };
  return {
    job,
    calls,
    decision_cache: null,
    first_output_ms: null,
    phases: [],
    recommendation: "Check the attempt timings.",
    reset_decisions: [],
    strategy: null,
    task_rule: false,
  };
}

export const logChoices: LogChoices = {
  connections: ["personal"],
  models: ["astra"],
  targets: ["route", "personal/astra"],
};

export function historyPage(...details: Detail[]): Jobs {
  return {
    as_of: Math.floor(Date.now() / 1000),
    items: details.map(({ job, calls }) => ({ ...job, calls })),
    next_cursor: null,
  };
}

export function accountToken(
  name: string,
  id: string,
  workspace_id: string,
): AccountToken {
  return {
    name,
    id,
    workspace_id,
    created: 1,
    expires: null,
    last_used: null,
    status: "active",
  };
}
