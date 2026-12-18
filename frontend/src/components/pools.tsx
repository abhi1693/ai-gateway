"use client";
import { FeatureFields, readFeatures, PoolFeatureSummary } from "./features";
import { useState } from "react";
import {
  useCreatePool,
  useUpdatePool,
  useDeletePool,
} from "@/lib/api/generated";
import { Workspace, Panel, type Context } from "./workspace";
import {
  Confirm,
  Edit,
  Facts,
  Missing,
  Table,
  recordId,
  type View,
} from "./resources";

function Body({ ctx, view }: { ctx: Context; view: View }) {
  const { data, busy, run, options } = ctx;
  const add = useCreatePool({ request: options });
  const update = useUpdatePool({ request: options });
  const remove = useDeletePool({ request: options });
  const connections = [
    ...data.subscriptions.map((name) => ({
      name,
      kind: "codex",
      label: "OpenAI · ChatGPT",
    })),
    ...data.managed_accounts.map((name) => ({
      name,
      kind: "managed",
      label: "OpenAI · Managed",
    })),
    ...Object.entries(data.providers).map(([name, p]) => ({
      name,
      kind: p.provider_id + "-" + (p.oauth ?? "direct"),
      label: p.provider_name + " · " + (p.oauth ? "OAuth" : "API"),
    })),
  ];
  const identify = (name: string) => connections.find((c) => c.name === name);
  const rows = Object.entries(data.pools).map(([name, members]) => ({
    name,
    members,
    provider: identify(members[0])?.label ?? "Unavailable",
  }));
  const current = rows.find((r) => r.name === recordId());
  const row = view === "edit" || view === "detail" ? current : undefined;
  const available = connections.filter(
    (c) => !rows.some((r) => r !== row && r.members.includes(c.name)),
  );
  const groups = Array.from(
    new Map(available.map((c) => [c.kind, c.label])).entries(),
  ).filter(([k]) => available.filter((c) => c.kind === k).length >= 2);
  const [kind, setKind] = useState(
    (row && identify(row.members[0])?.kind) || groups[0]?.[0] || "",
  );
  const [members, select] = useState(row?.members ?? []);
  const flags =
    row && Object.hasOwn(data.pool_features, row.name)
      ? data.pool_features[row.name]
      : undefined;
  const href = (name: string) => "/pools/" + name;
  function actions(name: string, compact = false) {
    return (
      <div className="actions">
        <Edit name={name} href={href(name)} compact={compact} />
        <Confirm
          label="Delete"
          title={"Delete pool " + name + "?"}
          busy={busy}
          compact={compact}
          action={() =>
            void run(async () => {
              await remove.mutateAsync({
                name,
                params: { revision: data.revision },
              });
              if (!compact) location.replace("/pools");
            }, "Pool deleted.")
          }
        >
          Connections stay available individually. Requests targeting pool/
          {name} will stop working.
        </Confirm>
      </div>
    );
  }
  if (view === "list")
    return (
      <Table
        label="pools"
        rows={rows}
        add="Add pool"
        href="/pools"
        empty="No pools yet. Group connections to share requests."
        columns={[
          {
            label: "Pool",
            value: (r) => r.name,
            render: (r) => <a href={href(r.name)}>{r.name}</a>,
          },
          { label: "Provider", value: (r) => r.provider },
          { label: "Connections", value: (r) => r.members.join(", ") },
          { label: "Actions", render: (r) => actions(r.name, true) },
        ]}
      />
    );
  if (view !== "add" && !row) return <Missing href="/pools" />;
  if (view === "detail" && row)
    return (
      <Panel title={row.name}>
        <div className="record-head">
          <strong>{row.provider}</strong>
          {actions(row.name)}
        </div>
        <Facts
          items={[
            ["X-AI-Provider", <code key="route">pool/{row.name}</code>],
            ["Connections", row.members.join(", ")],
            [
              "Selection",
              Object.hasOwn(data.providers, row.members[0])
                ? "Round robin among available connections"
                : "Account availability and usage limits",
            ],
          ]}
        />
        <h3>Pool features</h3>
        <PoolFeatureSummary flags={flags} />
        <p>
          Only connections allowed by the token and model settings can serve a
          request.
        </p>
      </Panel>
    );
  if (!groups.length)
    return (
      <Panel title="Two matching connections required">
        <p>
          <a href="/providers/add">Add another connection</a> with the same
          provider and connection type. A connection can belong to one pool.
        </p>
      </Panel>
    );
  return (
    <Panel title={row?.name ?? "New pool"}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          const form = new FormData(e.currentTarget);
          const name = row?.name ?? String(form.get("name"));
          const features = readFeatures(form);
          void run(async () => {
            await (row ? update : add).mutateAsync({
              name,
              data: { revision: data.revision, members, features },
            });
            location.assign(href(name));
          }, "Pool saved.");
        }}
      >
        {!row && (
          <label>
            Pool name
            <input
              name="name"
              required
              pattern="(?!add$)[a-zA-Z0-9_\-]+"
              title="Use letters, numbers, underscores or hyphens. The name add is reserved."
              maxLength={48}
            />
          </label>
        )}
        <label>
          Provider
          <select
            value={kind}
            onChange={(e) => {
              setKind(e.target.value);
              select([]);
            }}
          >
            {groups.map(([k, label]) => (
              <option key={k} value={k}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <div className="wide token-grid">
          {available
            .filter((c) => c.kind === kind)
            .map(({ name }) => (
              <label className="check" key={name}>
                <input
                  type="checkbox"
                  checked={members.includes(name)}
                  onChange={(e) =>
                    select(
                      e.target.checked
                        ? [...members, name]
                        : members.filter((n) => n !== name),
                    )
                  }
                />
                {name}
              </label>
            ))}
        </div>
        <small className="wide">
          Choose at least two connections. Each can belong to one pool. Clients
          can still select an individual connection.
        </small>
        <div className="wide">
          <h3>Pool features</h3>
          <p>
            These settings apply to every model routed through this pool. Block
            disables a feature across the pool. Allow enables it where supported
            unless a connection or model explicitly blocks it. Direct requests
            keep their own settings.
          </p>
        </div>
        <FeatureFields key={kind} flags={flags} busy={busy} />
        <div className="actions wide">
          <a className="button" href={row ? href(row.name) : "/pools"}>
            Cancel
          </a>
          <button className="primary" disabled={busy || members.length < 2}>
            Save pool
          </button>
        </div>
      </form>
    </Panel>
  );
}
export function Pools({ view }: { view: View }) {
  const pages = {
    list: undefined,
    add: "Add pool",
    detail: "Pool details",
    edit: "Edit pool",
  };
  return (
    <Workspace
      title="Pools"
      page={pages[view]}
      description="Share requests across selected connections from the same provider."
    >
      {(ctx) => <Body ctx={ctx} view={view} />}
    </Workspace>
  );
}
