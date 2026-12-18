import type { TokenInfo } from "@/lib/api/generated";
export const tokenState = (t: TokenInfo, now: number) => {
  const p = t.policy;
  return p.expires && p.expires <= now
    ? "Expired"
    : p.paused
      ? "Paused"
      : p.connections?.length === 0
        ? "No connections"
        : p.budget && (t.used >= p.budget || t.unreported)
          ? "Budget blocked"
          : t.pending
            ? "Awaiting usage"
            : "Active";
};
