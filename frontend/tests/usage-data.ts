import type { UsageCell, UsageReport } from "@/lib/api/generated";

export function usageCell(
  label: string | null,
  tokens: number,
  cost: string | null,
): UsageCell {
  return {
    label,
    column: null,
    calls: Math.ceil(tokens / 800),
    requests: Math.ceil(tokens / 900),
    tokens,
    missing_tokens: 0,
    input_tokens: Math.round(tokens * 0.75),
    output_tokens: Math.round(tokens * 0.25),
    cached: Math.round(tokens * 0.25),
    hits: Math.floor(tokens / 2500),
    cost,
    saved: cost == null ? null : String(Number(cost) * 0.1),
    unpriced: cost == null ? 1 : 0,
    latest: 1798632000,
  };
}

export function usageReport(overrides: Partial<UsageReport> = {}): UsageReport {
  return {
    as_of: 1798632000,
    start: 1798545600,
    choices: {
      model: ["gpt-4o", "claude-sonnet-4"],
      provider: ["openai", "anthropic"],
      project: ["engineering", "support"],
      token: ["team"],
      operation: ["chat"],
      source: ["api"],
      alias: ["assistant"],
    },
    token_names: { team: "Engineering" },
    total: usageCell(null, 480000, "32.40"),
    projects: [
      usageCell("engineering", 280000, "15.20"),
      usageCell("support", 120000, "9.10"),
      usageCell("marketing", 80000, "8.10"),
    ],
    models: [
      usageCell("gpt-4o", 232000, "12.10"),
      usageCell("claude-sonnet-4", 175000, "18.50"),
      usageCell("gemini-2.5-flash", 73000, "1.80"),
    ],
    cells: [
      { ...usageCell("openai", 232000, "12.10"), column: "2026-12-30" },
      { ...usageCell("anthropic", 175000, "18.50"), column: "2026-12-30" },
      { ...usageCell("google", 73000, "1.80"), column: "2026-12-30" },
    ],
    truncated: false,
    users: [{ month: "2026-12", active: 8, priced: 7, median: 1.23, p90: 3.6 }],
    chats: [usageCell("a".repeat(32), 24000, "1.25")],
    recent: [
      {
        ...usageCell("f".repeat(32), 1450, "0.12"),
        requests: 1,
        column: "gpt-4o",
      },
    ],
    more: false,
    ...overrides,
  };
}
