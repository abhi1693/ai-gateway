"use client";
import { useState } from "react";
import { Plug } from "lucide-react";
import { Link, Icon, Select } from "@/ui/atoms";
import { Combobox } from "@/ui/molecules/fields";
import { Workspace, type Context } from "./workspace";
import { getConnections, href, ProviderIcon } from "./connections";
import { ConnectionUsage } from "./usage";
import { tokenState } from "./token-state";
import { useWorkspaceMonitoring } from "./monitoring/summary";
import { Trend } from "./monitoring/trend";
import { Problem, Refresh, ms, number, ratio } from "./monitoring/shared";
import { requestLink, periods } from "./monitoring/links";
import { quotaStatus } from "./quota";
import type { Overview } from "@/lib/api/generated";

function Traffic({ data }: { data: Overview }) {
  const m = data.current;
  return (
    <section className="provider-traffic monitor">
      <dl className="provider-kpis">
        {[
          ["Requests", number(m.requests), number(m.pending) + " pending"],
          [
            "Completion",
            ratio(m.completed, m.requests),
            number(m.recovered) + " recovered",
          ],
          ["p95 latency", ms(m.p95_ms), "Completed requests"],
          [
            "Reported tokens",
            number(m.tokens),
            m.unknown_usage
              ? number(m.unknown_usage) + " incomplete"
              : number(m.calls) + " calls",
          ],
        ].map(([title, value, note]) => (
          <div key={title}>
            <dt>{title}</dt>
            <dd>{value}</dd>
            <small>{note}</small>
          </div>
        ))}
      </dl>
      {m.requests ? (
        <Trend data={data} />
      ) : (
        <p>No finished requests in this period.</p>
      )}
    </section>
  );
}

function Providers({ ctx }: { ctx: Context }) {
  const { data } = ctx;
  const connections = getConnections(data);
  const [selected, setSelected] = useState("");
  const [period, setPeriod] = useState<keyof typeof periods>("24h");
  const params = { period, mode: "live" as const };
  const q = useWorkspaceMonitoring(ctx, params);
  const report = q.data;
  const active =
    connections.find((c) => href(c) === selected) ?? connections[0];
  if (!active)
    return (
      <section className="first-use">
        <Icon icon={Plug} />
        <h2>Connect your first provider</h2>
        <p>
          Use Connections to link a provider account or self-hosted endpoint.
        </p>
      </section>
    );
  const traffic = new Map(report?.connections.map((c) => [c.name, c.current]));
  const capacity = new Map(report?.capacity.map((c) => [c.name, c]));
  const peak = Math.max(
    1,
    ...connections.map((c) => traffic.get(c.name)?.requests ?? 0),
  );
  const warnings = data.tokens.flatMap((t) => {
    const state = tokenState(t, Date.now() / 1000);
    return ["Budget blocked", "No connections"].includes(state)
      ? [
          <Link key={t.id} href={"/tokens/" + t.id}>
            {t.name} · {state}
          </Link>,
        ]
      : [];
  });
  for (const pool of report?.exhausted_pools ?? [])
    warnings.push(
      <Link key={"pool/" + pool} href={"/pools/" + pool}>
        {pool} · Pool exhausted
      </Link>,
    );
  for (const c of report?.connections ?? [])
    if (c.warnings.length)
      warnings.push(
        <Link
          key={"connection/" + c.name}
          href={requestLink({ ...params, connection: c.name })}
        >
          {c.name} · {c.warnings.join(" ")}
        </Link>,
      );
  return (
    <div className="provider-board">
      <header className="monitor provider-controls">
        <div className="monitor-bar">
          <div className="monitor-title">
            <Select
              aria-label="Traffic period"
              value={period}
              onChange={(e) =>
                setPeriod(e.target.value as keyof typeof periods)
              }
            >
              {Object.entries(periods).map(([key, name]) => (
                <option key={key} value={key}>
                  {name}
                </option>
              ))}
            </Select>
          </div>
          <Refresh
            time={report?.as_of}
            busy={q.isFetching}
            refresh={() => void q.refetch()}
          />
        </div>
      </header>
      <Problem error={q.error} />
      {!!warnings.length && (
        <section className="attention">
          <h2>Needs attention</h2>
          {warnings}
        </section>
      )}
      <div className="provider-panels">
        {report ? (
          <Traffic data={report} />
        ) : (
          <p role="status">
            {q.isPending ? "Loading traffic…" : "Traffic unavailable"}
          </p>
        )}
        <ConnectionUsage
          name={active.name}
          selector={
            <Combobox
              label="Usage connection"
              value={href(active)}
              choices={connections.map((c) => ({
                value: href(c),
                label: c.name,
                icon: <ProviderIcon id={c.id} />,
              }))}
              onChange={setSelected}
            />
          }
        />
      </div>
      <section className="provider-distribution">
        <h2>Traffic by connection</h2>
        <div className="provider-row provider-head" aria-hidden>
          <span>Connection</span>
          <span>Finished requests</span>
          <span>Completion</span>
          <span>p95 latency</span>
          <span>Quota now</span>
        </div>
        {connections
          .sort(
            (a, b) =>
              (traffic.get(b.name)?.requests ?? 0) -
              (traffic.get(a.name)?.requests ?? 0),
          )
          .map((c) => {
            const m = traffic.get(c.name);
            const slots = capacity.get(c.name);
            const count = m?.requests ?? 0;
            const status = quotaStatus(slots, report?.as_of ?? 0);
            return (
              <div className="provider-row" key={href(c)}>
                <div className="provider-name">
                  <ProviderIcon id={c.id} />
                  <div>
                    <Link href={href(c)}>{c.name}</Link>
                    <Link
                      href={
                        "/providers/connections?provider=" +
                        encodeURIComponent(c.id)
                      }
                      aria-label={c.brand + " connections"}
                    >
                      {c.brand}
                    </Link>
                  </div>
                </div>
                <Link
                  className="provider-volume"
                  href={requestLink({ ...params, connection: c.name })}
                  aria-label={"Requests for " + c.name}
                >
                  <span>
                    {report ? number(count) : "—"}
                    <small> requests</small>
                  </span>
                  <i aria-hidden>
                    <i style={{ width: (100 * count) / peak + "%" }} />
                  </i>
                </Link>
                <span>
                  <small>Completion </small>
                  {ratio(m?.completed ?? 0, count)}
                </span>
                <span>
                  <small>p95 </small>
                  {m?.p95_ms != null ? ms(m.p95_ms) : "—"}
                </span>
                <span data-quota={status}>
                  <small>Quota </small>
                  {status}
                  {slots?.quota?.model && " · " + slots.quota.model}
                </span>
              </div>
            );
          })}
      </section>
    </div>
  );
}
export function Dashboard() {
  return (
    <Workspace title="Providers">{(ctx) => <Providers ctx={ctx} />}</Workspace>
  );
}
