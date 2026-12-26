import type {
  Adjustment,
  BillLine,
  CallCost,
  Comparison,
  CostCalls,
  CostReport,
  CostControls,
  Proposal,
} from "@/lib/api/generated";
import { controls, costs, workspace } from "./app-data";

export const connection = "a1".repeat(16);
export const costControls: CostControls = {
  ...controls,
  subjects: {
    ...controls.subjects,
    provider: { openai: "OpenAI", local: "Local" },
    connection: { [connection]: "Production", dev: "Dev server" },
    service: { [connection]: "openai", dev: "local" },
  },
};

export function charge(overrides: Partial<CallCost> = {}): CallCost {
  return {
    accepted: true,
    alias: null,
    alias_path: [],
    basis: "Private rates",
    benchmark: false,
    canonical: null,
    catalog: null,
    channel: "api",
    chat_id: null,
    connection: "Production",
    connection_id: connection,
    created: costs.as_of - 120,
    creator: null,
    elapsed_ms: 25,
    host: null,
    id: "f1".repeat(16),
    internal_usd: null,
    job_id: null,
    lines: [],
    model: "Writer",
    offering: null,
    operation: "chat",
    ordinal: 1,
    outcome: "success",
    owner: workspace().owner,
    payer: "workspace",
    provider: "openai",
    quote: null,
    reason: null,
    reference: "gen-458",
    reported_model: null,
    reserved: "0",
    revision: 1,
    role: "primary",
    savings: null,
    source: "api",
    state: "estimated",
    success: true,
    token_id: "notebook",
    tokens: 10000,
    trace_id: "d5".repeat(16),
    turn_id: null,
    usd: "0.10",
    version: null,
    ...overrides,
  };
}

export function charges(
  items: CallCost[],
  more = false,
  incomplete = false,
): CostCalls {
  return { items, more, incomplete };
}

export const components: BillLine[] = [
  {
    item: "input",
    quantity: "10000",
    rate: "10",
    unit: "token",
    usd: "0.10",
    checked: costs.as_of - 600,
    source: "Catalog",
  },
  {
    item: "web_search",
    quantity: "2",
    rate: "5",
    unit: "search",
    usd: "0.01",
    source: "Contract",
  },
  {
    item: "image",
    quantity: "1",
    rate: "0.04",
    unit: "image",
    usd: "0.04",
    source: "Contract",
  },
];

export const history: Adjustment[] = [
  {
    created: costs.as_of - 60,
    previous: "0.10",
    reason: "provider_evidence",
    revision: 2,
    updated: "0.15",
  },
];

export function proposal(
  applied: boolean,
  id = charge().id,
  released = "0",
): Proposal {
  return {
    applied,
    calls: [
      {
        id,
        previous: "0.10",
        updated: "0.15",
        state: "reported",
        released,
        reason: null,
        delta: "0.05",
      },
    ],
    delta: "0.05",
    confirm: "8d".repeat(32),
  };
}

export const comparison: Comparison = {
  id: "b2".repeat(16),
  provider: "openai",
  connection_id: connection,
  incomplete: true,
  known: "0.35",
  usd: "0.50",
  difference: "0.15",
  unresolved: 1,
  start: Date.UTC(2025, 0, 1) / 1000,
  end: Date.UTC(2025, 0, 4) / 1000,
};

const unmetered = {
  ...costs.current,
  calls: 2,
  local: 1,
  local_tokens: 300,
  subscription: 1,
  subscription_tokens: 100,
  internal: "0.02",
  internal_samples: 1,
};
export function costReport(unresolved = 0): CostReport {
  const current = {
    ...unmetered,
    calls: 2 + unresolved,
    unresolved,
    metered: unresolved,
  };
  return {
    ...costs,
    current,
    incomplete: true,
    groups: [{ id: connection, name: "Production", current, previous: null }],
  };
}
