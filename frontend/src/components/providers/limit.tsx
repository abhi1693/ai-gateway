"use client";

import { Progress } from "@/ui/atoms";
import { quotaLabel } from "@/components/quota";
import type { UsageWindow } from "@/lib/api/generated";
import { date } from "@/ui/date";

function reset(seconds: number, now: number) {
  const minutes = Math.ceil((seconds - now) / 60);
  if (minutes <= 0) return "Reset time passed";
  if (minutes < 60) return "Resets in " + minutes + "m";
  const hours = Math.floor(minutes / 60);
  return (
    "Resets in " +
    (hours >= 24
      ? Math.floor(hours / 24) +
        "d " +
        (hours % 24) +
        "h" +
        (minutes % 60 ? " " + (minutes % 60) + "m" : "")
      : hours + "h " + (minutes % 60) + "m")
  );
}

export function Limit({
  item,
  now,
}: Readonly<{ item: UsageWindow; now: number }>) {
  const { used_percent, remaining, limit, resets_at } = item;
  const used =
    used_percent ??
    (remaining != null && limit
      ? Math.max(0, 100 - (100 * remaining) / limit)
      : null);
  const expired = resets_at != null && resets_at <= now;
  const title = quotaLabel(item);
  return (
    <div className="usage-card">
      <b>{title}</b>
      <div>
        <strong>
          {used_percent != null
            ? Math.max(0, 100 - used_percent) + "%"
            : (remaining?.toLocaleString() ?? "Unknown")}
        </strong>{" "}
        {expired ? "at last report" : "remaining"}
      </div>
      {used != null && !expired && (
        <Progress label={title + " remaining"} value={100 - used} />
      )}
      <small>
        {limit != null && "Limit " + limit.toLocaleString() + " · "}
        {resets_at
          ? reset(resets_at, now) + " · " + date(resets_at)
          : "Reset time not reported"}
      </small>
    </div>
  );
}
