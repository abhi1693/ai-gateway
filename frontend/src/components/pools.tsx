"use client";
import { Summary as CostSummary } from "./costs/shared";
import { visit, replacePage, scopedHref } from "@/lib/navigation";
import { requestLink } from "./monitoring/links";
import { OpenPlayground } from "./playground/links";
import { Button, Link, Input, Select, Label } from "@/ui/atoms";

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
      id: "openai",
      kind: "codex",
      label: "OpenAI · ChatGPT",
    })),
    ...data.managed_accounts.map((name) => ({
      name,
      id: "openai",
      kind: "managed",
      label: "OpenAI · Managed",
    })),
    ...Object.entries(data.providers).map(([name, p]) => ({
      name,
      id: p.provider_id,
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
  const [filter, setFilter] = useState(
    () => new URLSearchParams(location.search).get("provider") ?? "",
  );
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
  const decision = connections.find((c) => c.kind === kind)?.id === "typesafe";
  const [members, select] = useState(row?.members ?? []);
  const flags =
    row && Object.hasOwn(data.pool_features, row.name)
      ? data.pool_features[row.name]
      : undefined;
  const href = (name: string) => "/pools/" + name;
  function actions(name: string, compact = false) {
    return (
      <div className="actions">
        {!compact && !decision && <OpenPlayground target={"pool/" + name} />}
        <Edit name={name} href={href(name)} compact={compact} />
        <Confirm
          label="Delete"
          title={"Delete pool " + name + "?"}
          busy={busy}
          compact={compact}
          action={() =>
            run(async () => {
              await remove.mutateAsync({
                name,
                params: { revision: data.revision },
              });
              if (!compact) replacePage("/pools");
            }, "Pool deleted.")
          }
        >
          Provider accounts stay available individually. Requests targeting
          pool/
          {name} will stop working.
        </Confirm>
      </div>
    );
  }
  if (view === "list")
    return (
      <Table
        label="pools"
        rows={rows.filter(
          (r) => !filter || identify(r.members[0])?.id === filter,
        )}
        tools={
          filter && (
            <Button
              onClick={() => {
                setFilter("");
                history.replaceState(null, "", scopedHref("/pools"));
              }}
            >
              Show all pools
            </Button>
          )
        }
        add="Add pool"
        href="/pools"
        empty="No pools yet. Group provider accounts to share requests."
        columns={[
          {
            label: "Pool",
            value: (r) => r.name,
            render: (r) => <Link href={href(r.name)}>{r.name}</Link>,
          },
          { label: "Provider", value: (r) => r.provider },
          { label: "Provider accounts", value: (r) => r.members.join(", ") },
          {
            label: "Actions",
            rowAction: true,
            render: (r) => actions(r.name, true),
          },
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
        <Link href={requestLink({ pool: row.name })}>View requests</Link>
        <CostSummary filters={{ pool: row.name, group: "role" }} showTop />
        <Facts
          items={[
            ["X-AI-Provider", <code key="route">pool/{row.name}</code>],
            ["Provider accounts", row.members.join(", ")],
            [
              "Selection",
              Object.hasOwn(data.providers, row.members[0])
                ? "Round robin among available accounts"
                : "Account availability and usage limits",
            ],
          ]}
        />
        {decision ? (
          <p>
            Decision endpoint <code>POST /v1/systemone</code>
          </p>
        ) : (
          <>
            <h3>Pool features</h3>
            <PoolFeatureSummary flags={flags} />
          </>
        )}
        <p>
          Only provider accounts allowed by the token and model settings can
          serve a request.
        </p>
      </Panel>
    );
  if (!groups.length)
    return (
      <Panel title="Two matching accounts required">
        <p>
          <Link href="/providers/connections/add">Add another account</Link>{" "}
          with the same provider and account type. An account can belong to one
          pool.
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
            visit(href(name));
          }, "Pool saved.");
        }}
      >
        {!row && (
          <Label>
            Pool name
            <Input
              name="name"
              required
              pattern="(?!add$)[a-zA-Z0-9_\-]+"
              title="Use letters, numbers, underscores or hyphens. The name add is reserved."
              maxLength={48}
            />
          </Label>
        )}
        <Label>
          Provider
          <Select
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
          </Select>
        </Label>
        <div className="wide token-grid">
          {available
            .filter((c) => c.kind === kind)
            .map(({ name }) => (
              <Label className="check" key={name}>
                <Input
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
              </Label>
            ))}
        </div>
        <small className="wide">
          Choose at least two provider accounts. Each can belong to one pool.
          Clients can still select an individual account.
        </small>
        {!decision && (
          <>
            <div className="wide">
              <h3>Pool features</h3>
              <p>
                These settings apply to every model routed through this pool.
                Block disables a feature across the pool. Allow enables it where
                supported unless a provider account or model explicitly blocks
                it. Direct requests keep their own settings.
              </p>
            </div>
            <FeatureFields key={kind} flags={flags} busy={busy} />
          </>
        )}
        <div className="actions wide">
          <Link variant="secondary" href={row ? href(row.name) : "/pools"}>
            Cancel
          </Link>
          <Button variant="primary" disabled={busy || members.length < 2}>
            Save pool
          </Button>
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
      description={
        view === "list"
          ? undefined
          : "Share requests across selected provider accounts from the same provider."
      }
    >
      {(ctx) => <Body ctx={ctx} view={view} />}
    </Workspace>
  );
}
