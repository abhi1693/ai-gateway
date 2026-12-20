"use client";

import { useEffect, useState } from "react";
import { poll } from "@/lib/api/polling";
import { Activity, Gauge } from "lucide-react";
import { Link, Progress } from "@/ui/atoms";
import { DetailSection } from "@/ui/templates/detail";
import { requestLink } from "./monitoring/links";
import { quotaLabel } from "./quota";
import {
  useGetProviderUsage,
  type Quota,
  type UsageWindow,
  type Totals,
} from "../lib/api/generated";

function date(seconds: number) {
  return new Date(seconds * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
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

export function AccountLimits({
  quota,
  subscription,
}: {
  quota?: Quota | null;
  subscription: boolean;
}) {
  const [now, tick] = useState(() => Date.now() / 1000);
  const hasResets = quota?.windows.some((w) => w.resets_at);
  useEffect(() => {
    if (!hasResets) return;
    const timer = setInterval(() => tick(Date.now() / 1000), 15000);
    return () => clearInterval(timer);
  }, [hasResets]);
  return (
    <DetailSection
      title="Account limits"
      icon={Gauge}
      action={quota?.plan && <span>{quota.plan.toUpperCase()}</span>}
    >
      {quota?.ordinary_usage_allowed === false && (
        <strong>Provider reports ordinary usage is unavailable.</strong>
      )}
      {quota?.windows.length ? (
        <div className="usage-grid">
          {quota.windows.map((w, i) => (
            <Limit key={i} item={w} now={now} />
          ))}
        </div>
      ) : (
        <p className="detail-note">
          {subscription
            ? "Account limits are unavailable. Check the provider account or try again."
            : "No rate limits reported. Limits appear when the provider returns them with a request."}
        </p>
      )}
      {quota && (
        <div className="detail-foot">
          <small>
            {quota.model && "Reported for " + quota.model + " · "}Checked{" "}
            {date(quota.checked_at)}
          </small>
          {quota.reset_credits != null && (
            <span>Reset credits available · {quota.reset_credits}</span>
          )}
        </div>
      )}
    </DetailSection>
  );
}

function UsageRow({ title, totals }: { title: string; totals: Totals }) {
  return (
    <tr>
      <th scope="row">{title}</th>
      <td>{totals.requests?.toLocaleString()}</td>
      <td>
        {totals.tokens?.toLocaleString()}
        {!!totals.unreported && (
          <small>
            {totals.unreported.toLocaleString()} requests missing token counts
          </small>
        )}
      </td>
    </tr>
  );
}

export function ConnectionUsage({ name }: { name: string }) {
  const { data, isError } = useGetProviderUsage(name, { query: poll(60_000) });
  return (
    <>
      {data && (
        <AccountLimits quota={data.quota} subscription={data.subscription} />
      )}
      <DetailSection
        title="Workspace usage"
        icon={Activity}
        action={
          <Link href={requestLink({ connection: name })}>View requests</Link>
        }
      >
        {isError && (
          <p role="alert">
            Usage is temporarily unavailable.
            {data && " Showing the last report."}
          </p>
        )}
        {!data && !isError && <small role="status">Loading usage…</small>}
        {data && (
          <>
            <table
              className="usage-table"
              aria-label="Requests through this gateway"
            >
              <thead>
                <tr>
                  <th scope="col">Period (UTC)</th>
                  <th scope="col">Requests</th>
                  <th scope="col">Reported tokens</th>
                </tr>
              </thead>
              <tbody>
                <UsageRow title="Today" totals={data.day} />
                <UsageRow title="This month" totals={data.month} />
              </tbody>
            </table>
            <small className="detail-updated">
              {data.last_used
                ? "Last used " + date(data.last_used)
                : "No recorded requests"}
            </small>
          </>
        )}
      </DetailSection>
    </>
  );
}
