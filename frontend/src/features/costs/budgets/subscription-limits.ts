import type { UsageWindow } from "@/lib/api/generated";
import type { modes } from "./policy";

export type Subscription = {
  name: string;
  title: string;
  url: string;
  caps: Record<string, number>;
  tracking: Record<string, number>;
};
export type WindowBudget = {
  subscription: Subscription;
  minutes: string;
  description: string;
  limit: number;
  mode: keyof typeof modes;
  used?: number;
  reset?: number;
};

// An unknown or stale source can mask a higher usage for the same period.
export function usage(
  windows: UsageWindow[] | undefined,
  minutes: string,
  now = Date.now() / 1000,
): Pick<WindowBudget, "used" | "reset"> {
  let highest: { used: number; reset?: number } | undefined;
  for (const window of windows ?? []) {
    if (String(window.minutes) !== minutes) continue;
    const { used_percent: used, resets_at: reset } = window;
    if (used == null || (reset != null && reset <= now)) return {};
    if (!highest || used > highest.used)
      highest = { used, reset: reset ?? undefined };
  }
  return highest ?? {};
}

// Existing periods remain editable even if they disappeared from the latest report.
export function editedLimits(
  values: FormData,
  periods: Set<string>,
  current: Pick<Subscription, "caps" | "tracking">,
) {
  const enforced: Subscription["caps"] = {};
  const tracked: Subscription["tracking"] = {};
  const changes = new Set<"created" | "updated" | "deleted">();
  for (const key of periods) {
    const value = values.get(key);
    const existed = Object.hasOwn(current.caps, key);
    if (!value) {
      if (existed) changes.add("deleted");
      continue;
    }
    const track = values.get("policy-" + key) !== "enforce";
    const limit = Number(value);
    const target = track ? tracked : enforced;
    target[key] = limit;
    if (!existed) changes.add("created");
    else if (
      limit !== current.caps[key] ||
      track !== Object.hasOwn(current.tracking, key)
    )
      changes.add("updated");
  }
  return { enforced, tracked, changes };
}
