"use client";
import type { ReactNode } from "react";
import { Link } from "@/ui/atoms";
import {
  getGetMonitoringQueryKey,
  useGetMonitoring,
  type GetMonitoringParams,
  type MonitoringTotals,
  type Overview,
} from "@/lib/api/generated";
import type { Context } from "../workspace";
import { requestLink } from "./links";
import { ms, number, ratio, usd } from "./shared";

export function useWorkspaceMonitoring(
  ctx: Context,
  params: GetMonitoringParams,
) {
  return useGetMonitoring(params, {
    query: {
      queryKey: [...getGetMonitoringQueryKey(params), ctx.data.owner],
      refetchInterval: 30000,
      retry: 1,
    },
    request: ctx.options,
  });
}
const delivery = (x: MonitoringTotals) =>
  x.unobserved_writes ? "Unknown" : ratio(x.sent, x.requests);
const percent = (value: number, total: number) =>
  total ? value / total : null;
export const accepted = (x: MonitoringTotals) => percent(x.accepted, x.rated);
export const unsuccessful = (x: MonitoringTotals) => x.requests - x.completed;
export function change(
  value: number | null,
  base: number | null | undefined,
  scale = false,
) {
  if (value == null || base == null) return null;
  const diff = value - base;
  if (!diff || (Math.abs(diff * 100) < 0.05 && scale)) return "No change";
  const sign = diff > 0 ? "+" : "−";
  if (scale) return sign + number(Math.abs(diff) * 100) + " pp";
  return base ? sign + number((Math.abs(diff) / base) * 100) + "%" : "New";
}
export function Summary({ data }: { data: Overview }) {
  const m = data.current,
    p = data.previous;
  const scope = { period: data.period, mode: data.mode };
  function stat(
    name: string,
    value: ReactNode,
    note: string,
    delta?: string | null,
    href?: string,
  ) {
    return (
      <div>
        <dt>{href ? <Link href={href}>{name}</Link> : name}</dt>
        <dd>{value}</dd>
        <dd>
          <small>{note}</small>
          {delta && <small className="comparison">{delta}</small>}
        </dd>
      </div>
    );
  }
  return (
    <>
      <dl className="monitor-stats">
        {stat(
          "Finished",
          number(m.requests),
          number(m.pending) + " pending",
          change(m.requests, p?.requests),
          requestLink(scope),
        )}
        {stat(
          "Delivered",
          delivery(m),
          number(m.sent) + " confirmed writes",
          !m.unobserved_writes && p && !p.unobserved_writes
            ? change(
                percent(m.sent, m.requests),
                percent(p.sent, p.requests),
                true,
              )
            : null,
        )}
        {stat(
          "Failures",
          number(m.failed + (m.outcomes.deadline ?? 0)),
          number(m.outcomes.deadline ?? 0) + " timed out",
          change(
            m.failed + (m.outcomes.deadline ?? 0),
            p ? p.failed + (p.outcomes.deadline ?? 0) : null,
          ),
        )}
        {stat(
          "Recovered",
          number(m.recovered),
          number(m.retries) +
            (m.retries === 1 ? " retry in total" : " retries in total"),
          change(m.recovered, p?.recovered),
          requestLink({ ...scope, outcome: "recovered" }),
        )}
        {stat(
          "p95 latency",
          ms(m.p95_ms),
          "Completed requests",
          change(m.p95_ms, p?.p95_ms),
        )}
        {stat(
          "Acceptance",
          ratio(m.accepted, m.rated),
          m.rated
            ? number(m.accepted) + " of " + number(m.rated) + " rated"
            : "Unrated",
          change(accepted(m), p ? accepted(p) : null, true),
        )}
        {stat(
          "Feedback",
          ratio(m.rated, m.completed),
          number(m.completed) + " completed",
          change(
            percent(m.rated, m.completed),
            p ? percent(p.rated, p.completed) : null,
            true,
          ),
        )}
        {stat(
          "Reported tokens",
          number(m.tokens),
          m.unknown_usage
            ? number(m.unknown_usage) + " incomplete"
            : usd(m.usage_estimate_usd) + " estimate",
          change(m.tokens, p?.tokens),
        )}
      </dl>
      <small>
        {p
          ? "Changes compare the previous equal period (" +
            number(p.requests) +
            " finished). Rate changes use percentage points."
          : "No complete comparison period with activity in retained history."}{" "}
        Latency percentiles are approximate.
      </small>
      {!!m.unobserved_writes && (
        <p className="monitor-note">
          Final write data is missing for {number(m.unobserved_writes)}{" "}
          requests. Some observations may still be arriving.
        </p>
      )}
    </>
  );
}
