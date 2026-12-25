import type { Spend } from "@/lib/api/generated";

export const usd = (v: number | string | null | undefined) => {
  if (v == null) return "—";
  const n = Number(v);
  function precision() {
    if (Math.abs(n) >= 1) return 4;
    return Math.abs(n) >= 0.01 ? 6 : 12;
  }
  return n.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: precision(),
  });
};

export function hasSpend(s?: Spend): boolean {
  return !!s && (s.priced > 0 || Number(s.known) > 0);
}

export function known(s: Spend) {
  function billingSource() {
    if (s.subscription && !s.local) return "Subscription";
    if (s.local && !s.subscription) return "Local";
    return s.calls ? "Unmetered" : "No calls";
  }
  if (!s.metered) return billingSource();
  return !s.priced && !Number(s.known) ? "Unpriced" : usd(s.known);
}
