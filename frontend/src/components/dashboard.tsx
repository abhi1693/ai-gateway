"use client";
import { useState } from "react";
import { ArrowRight, KeyRound, Plug } from "lucide-react";
import { Link, Icon } from "@/ui/atoms";
import { Combobox } from "@/ui/molecules/fields";
import { Workspace, type Context } from "./workspace";
import { getConnections, href, ProviderIcon } from "./connections";
import { ConnectionUsage } from "./usage";
import { tokenState } from "./token-state";

function Overview({ data }: Pick<Context, "data">) {
  const connections = getConnections(data);
  const [selected, setSelected] = useState("");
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
  const recent = data.tokens
    .filter((t) => t.last_used)
    .sort((a, b) => Number(b.last_used) - Number(a.last_used))
    .slice(0, 3);
  const now = Date.now() / 1000;
  const warnings = data.tokens.filter((t) =>
    ["Budget blocked", "No connections"].includes(tokenState(t, now)),
  );
  const providers = new Map<string, typeof connections>();
  for (const c of connections) {
    const group = providers.get(c.id);
    if (group) group.push(c);
    else providers.set(c.id, [c]);
  }
  return (
    <div className="dashboard">
      {!!warnings.length && (
        <section className="attention">
          <h2>Needs attention</h2>
          {warnings.map((t) => (
            <Link key={t.id} href={"/tokens/" + t.id}>
              {t.name} · {tokenState(t, now)}
            </Link>
          ))}
        </section>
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
      <div className="overview">
        <section>
          <h2>Provider coverage</h2>
          <table>
            <thead>
              <tr>
                <th>Provider</th>
                <th>Connections</th>
                <th>Pools</th>
              </tr>
            </thead>
            <tbody>
              {Array.from(providers, ([id, group]) => {
                const pools = Object.entries(data.pools).filter(([, members]) =>
                  group.some((c) => members.includes(c.name)),
                );
                const url =
                  "/providers/connections?provider=" + encodeURIComponent(id);
                return (
                  <tr key={id}>
                    <th scope="row">
                      <Link href={url} className="identity">
                        <ProviderIcon id={id} />
                        {group[0].brand}
                      </Link>
                    </th>
                    <td>
                      <Link
                        href={url}
                        aria-label={group[0].brand + " connections"}
                      >
                        {group.length}
                        <span>
                          {" "}
                          {group.length === 1 ? "connection" : "connections"}
                        </span>
                      </Link>
                    </td>
                    <td>
                      {pools.length ? (
                        <Link
                          href={
                            pools.length === 1
                              ? "/pools/" + pools[0][0]
                              : "/pools?provider=" + encodeURIComponent(id)
                          }
                        >
                          {pools.length} {pools.length === 1 ? "pool" : "pools"}
                        </Link>
                      ) : (
                        "0 pools"
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </section>
        <section>
          <h2>Recent activity</h2>
          {recent.map((t) => (
            <Link className="activity" key={t.id} href={"/tokens/" + t.id}>
              <Icon icon={KeyRound} />
              <span>
                {t.name}
                <small>
                  {tokenState(t, now)} · Last request{" "}
                  {new Date(Number(t.last_used) * 1000).toLocaleString(
                    undefined,
                    { dateStyle: "medium", timeStyle: "short" },
                  )}
                </small>
              </span>
              <Icon icon={ArrowRight} />
            </Link>
          ))}
          {!data.tokens.length ? (
            <Link href="/tokens/add">Create API token</Link>
          ) : (
            !recent.length && <p>No requests recorded yet.</p>
          )}
        </section>
      </div>
    </div>
  );
}
export function Dashboard() {
  return (
    <Workspace title="Providers">
      {({ data }) => <Overview data={data} />}
    </Workspace>
  );
}
