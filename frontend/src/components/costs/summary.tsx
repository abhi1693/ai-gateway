"use client";

import { ArrowUpRight, ChevronRight } from "lucide-react";
import { workspaceId } from "@/lib/navigation";
import { Icon, Link } from "@/ui/atoms";
import { number } from "@/components/monitoring/format";
import {
  type Filters,
  dimensions,
  usd,
  hasSpend,
  known,
  costLink,
  useCosts,
  useControls,
  matchBudget,
} from "./shared";

export function Summary({
  filters = {},
  workspace = !!workspaceId(),
  inline = false,
  title = "Costs this month",
  showTop = false,
  limits = true,
}: Readonly<{
  filters?: Filters;
  workspace?: boolean;
  inline?: boolean;
  title?: string;
  showTop?: boolean;
  limits?: boolean;
}>) {
  const q = useCosts(workspace, filters);
  const caps = useControls(workspace, !inline && limits);
  const url = costLink(filters, inline ? "calls" : "summary", workspace);
  const s = q.data?.current;
  if (inline)
    return s && hasSpend(s) ? (
      <Link
        className="cost-inline"
        href={url}
        title={title + " · Known API spend"}
      >
        {title} · {usd(s.known)}
        <Icon icon={ArrowUpRight} />
      </Link>
    ) : null;
  const cap = caps.data?.budgets.find((b) =>
    matchBudget(b, filters, workspace),
  );
  if (!s || (!hasSpend(s) && !Number(s.reserved) && s.internal == null && !cap))
    return null;
  const details = filters.group === "role" || filters.group === "offering";
  const usage = q.data?.groups.filter((g) => hasSpend(g.current)) ?? [];
  const top = usage[0];
  return (
    <section className="account-panel cost-strip" aria-label={title}>
      <header className="usage-heading">
        <h2>{title}</h2>
        <Link href={url}>
          View costs <Icon icon={ChevronRight} />
        </Link>
      </header>
      <dl className="cost-stats">
        {hasSpend(s) && (
          <div>
            <dt>Known API spend</dt>
            <dd>{usd(s.known)}</dd>
          </div>
        )}
        {Number(s.reserved) > 0 && (
          <div>
            <dt>Reserved</dt>
            <dd>{usd(s.reserved)}</dd>
          </div>
        )}
        {s.subscription > 0 && (
          <div>
            <dt>Subscription calls</dt>
            <dd>{number(s.subscription)}</dd>
          </div>
        )}
        {s.local > 0 && (
          <div>
            <dt>Local calls</dt>
            <dd>{number(s.local)}</dd>
          </div>
        )}
        {s.internal != null && (
          <div>
            <dt>Local allocation</dt>
            <dd>{usd(s.internal)}</dd>
          </div>
        )}
        {cap && (
          <div>
            <dt>Monthly budget left</dt>
            <dd>
              {usd(cap.available)} of {usd(cap.limit_usd)}
            </dd>
          </div>
        )}
        {showTop && !details && top && (
          <div>
            <dt>Top {dimensions[filters.group ?? "provider"].toLowerCase()}</dt>
            <dd>{top.name}</dd>
          </div>
        )}
      </dl>
      {details && usage.length > 0 && (
        <dl
          className="cost-stats cost-groups"
          aria-label={
            filters.group === "role" ? "Cost by role" : "Cost by offering"
          }
        >
          {usage.slice(0, 4).map((row) => (
            <div key={row.id}>
              <dt>{row.name}</dt>
              <dd>
                {known(row.current)} · {number(row.current.calls)}{" "}
                {row.current.calls === 1 ? "call" : "calls"}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}
