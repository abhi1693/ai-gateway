import type { AccountToken, TokenInfo } from "@/lib/api/generated";

const states = {
  active: "Active",
  expired: "Expired",
  paused: "Paused",
  no_accounts: "No provider accounts",
  budget_blocked: "Budget blocked",
  pending: "Awaiting usage",
} as const;

export const tokenState = (t: TokenInfo | AccountToken, now: number) => {
  const expires = "policy" in t ? t.policy.expires : t.expires;
  return expires && expires <= now ? "Expired" : states[t.status];
};
