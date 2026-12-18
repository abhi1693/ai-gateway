"use client";

import { useEffect, useState, type ReactNode } from "react";
import { Progress, IconButton } from "@/ui/atoms";
import { RefreshCw } from "lucide-react";
import {
  useGetProviderUsage,
  type UsageWindow,
  type Totals,
} from "../lib/api/generated";

function date(seconds: number) {
  return new Date(seconds * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

function duration(minutes: number) {
  if (minutes === 10080) return "Weekly";
  if (minutes === 1440) return "Daily";
  return minutes % 60 === 0 ? minutes / 60 + "-hour" : minutes + "-minute";
}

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

function Limit({ item, now }: { item: UsageWindow; now: number }) {
  const { used_percent, remaining, limit, resets_at, minutes, label } = item;
  const used =
    used_percent ??
    (remaining != null && limit
      ? Math.max(0, 100 - (100 * remaining) / limit)
      : null);
  const expired = resets_at != null && resets_at <= now;
  const title = [
    label === "codex" && minutes ? "" : label,
    minutes ? duration(minutes) + " limit" : "",
  ]
    .filter(Boolean)
    .join(" · ");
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
      {limit != null && <span>Limit {limit.toLocaleString()}</span>}
      <span>
        {resets_at
          ? reset(resets_at, now) + " · " + date(resets_at)
          : "Reset time not reported"}
      </span>
    </div>
  );
}

function Activity({ title, totals }: { title: string; totals: Totals }) {
  return (
    <div>
      <b>{title}</b>
      <div>
        {totals.requests?.toLocaleString()} requests ·{" "}
        {totals.tokens?.toLocaleString()} reported tokens
      </div>
      {!!totals.unreported && (
        <span>
          Missing token counts for {totals.unreported.toLocaleString()} requests
        </span>
      )}
    </div>
  );
}

export function ConnectionUsage({
  name,
  selector,
}: {
  name: string;
  selector?: ReactNode;
}) {
  const { data, isFetching, isError, refetch, dataUpdatedAt } =
    useGetProviderUsage(name, { query: { refetchInterval: 60_000, retry: 1 } });
  const [now, tick] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const timer = setInterval(() => tick(Date.now() / 1000), 15000);
    return () => clearInterval(timer);
  }, []);
  const q = data?.quota;
  return (
    <section className="connection-usage" aria-label="Usage and limits">
      <div className="usage-line">
        <h2>{selector ? "Usage" : "Usage and limits"}</h2>
        {selector}
        <IconButton
          variant="quiet"
          icon={RefreshCw}
          label={isFetching ? "Refreshing usage" : "Refresh usage"}
          onClick={() => void refetch()}
          disabled={isFetching}
        />
      </div>
      {!data && !isError && <small role="status">Loading usage…</small>}
      {isError ? (
        <span role="alert">Couldn’t refresh usage. Try again.</span>
      ) : (
        data && (
          <>
            {q && (
              <div className="usage-line">
                <span>
                  {q.source === "headers"
                    ? "Last reported for " + q.model
                    : [q.plan?.toUpperCase(), "Account limits"]
                        .filter(Boolean)
                        .join(" · ")}{" "}
                  · {date(q.checked_at)}
                </span>
                {q.reset_credits != null && (
                  <b>Reset credits available · {q.reset_credits}</b>
                )}
              </div>
            )}
            {q?.ordinary_usage_allowed === false && (
              <b>Provider reports ordinary usage is unavailable.</b>
            )}
            {q?.windows.length ? (
              <div className="usage-grid">
                {q.windows.map((w, i) => (
                  <Limit
                    key={i}
                    item={w}
                    now={Math.max(now, dataUpdatedAt / 1000)}
                  />
                ))}
              </div>
            ) : (
              <span>
                {data.subscription
                  ? "Account limits are unavailable. Check the connection or try again."
                  : "No rate limits reported. Limits appear when the provider returns them with a request."}
              </span>
            )}
            {selector ? (
              <div className="traffic">
                Router traffic today (UTC) ·{" "}
                <b>{data.day.requests?.toLocaleString()}</b> requests,{" "}
                <b>{data.day.tokens?.toLocaleString()}</b> reported tokens
                {!!data.day.unreported && (
                  <small>
                    {data.day.unreported} requests without token counts
                  </small>
                )}
              </div>
            ) : (
              <>
                <div className="usage-line">
                  <b>Inference traffic through this router · UTC</b>
                  <span>
                    {data.last_used
                      ? "Last used " + date(data.last_used)
                      : "No recorded requests"}
                  </span>
                </div>
                <div className="usage-grid">
                  <Activity title="Today" totals={data.day} />
                  <Activity title="This month" totals={data.month} />
                </div>
              </>
            )}
          </>
        )
      )}
    </section>
  );
}
