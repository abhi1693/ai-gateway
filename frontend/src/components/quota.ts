import type { Capacity, UsageWindow } from "@/lib/api/generated";
function duration(minutes: number) {
  if (minutes === 10080) return "Weekly";
  if (minutes === 1440) return "Daily";
  return minutes % 60 === 0 ? minutes / 60 + "-hour" : minutes + "-minute";
}

export function quotaLabel({ label, minutes }: UsageWindow) {
  return [
    label === "codex" && minutes ? "" : label,
    minutes ? duration(minutes) + " limit" : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

export function quotaStatus(row: Capacity | undefined, asOf: number) {
  if (row?.quota && asOf - row.quota.checked_at >= 300) return "Stale";
  if (row?.exhausted == null) return "Unknown";
  return row.exhausted ? "Exhausted" : "Available";
}
