"use client";
import { Features } from "./features";
import { useState } from "react";
import { RefreshCw } from "lucide-react";
import {
  Table,
  Confirm,
  Edit,
  Facts,
  Missing,
  recordId,
  type View,
} from "./resources";
import { Workspace, Panel, type Context } from "./workspace";
import {
  useListModels,
  useSaveModelRule,
  useDeleteModelRule,
} from "@/lib/api/generated";

type Model = {
  name: string;
  provider: string;
  enabled: boolean;
  explicit: boolean;
  visible: boolean;
  defaults: string[];
  accounts: string[];
};
// Model IDs may contain slashes. A single URL-safe segment encodes the provider and ID.
function key(provider: string, name: string) {
  return btoa(
    String.fromCharCode(
      ...new TextEncoder().encode(JSON.stringify([provider, name])),
    ),
  )
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/, "");
}
function href(row: Model) {
  return "/models/" + key(row.provider, row.name);
}
function Body({ ctx, view }: { ctx: Context; view: View }) {
  const { data, run, busy, options } = ctx;
  const query = useListModels();
  const catalog = query.data ?? [];
  const save = useSaveModelRule({ request: options });
  const remove = useDeleteModelRule({ request: options });
  const names = [
    ...Object.keys(data.providers),
    ...data.subscriptions,
    ...data.managed_accounts,
  ];
  const [filter, setFilter] = useState(() => {
    const p = new URLSearchParams(location.search).get("provider");
    return p && names.includes(p) ? p : "";
  });
  const [target, setTarget] = useState(filter || names[0] || "");
  const entries: Model[] = [];
  for (const provider of names) {
    const sources = catalog.filter((c) => c.source.split("/")[1] === provider);
    const rules = Object.hasOwn(data.rules, provider)
      ? data.rules[provider]
      : {};
    const visible = new Set(
      sources.flatMap((c) =>
        Object.entries(c.models ?? {})
          .filter(([, status]) => status !== "hidden")
          .map(([id]) => id),
      ),
    );
    for (const name of [
      ...new Set([
        ...visible,
        ...Object.keys(rules),
        ...Object.keys(data.features[provider]?.models ?? {}),
      ]),
    ].sort()) {
      const explicit = Object.hasOwn(rules, name);
      entries.push({
        name,
        provider,
        explicit,
        visible: visible.has(name),
        enabled: explicit ? rules[name] : true,
        defaults: sources
          .filter((s) => s.defaults?.includes(name))
          .map((s) => s.source.split("/")[1]),
        accounts: sources
          .filter(
            (s) =>
              s.models &&
              Object.hasOwn(s.models, name) &&
              s.models[name] !== "hidden",
          )
          .map((s) => s.source.split("/")[1]),
      });
    }
  }
  const row = entries.find((m) => key(m.provider, m.name) === recordId());
  const group =
    row &&
    Object.entries(data.pools).find(([, members]) =>
      members.includes(row.provider),
    )?.[0];
  const current =
    view === "list" ? filter : view === "add" ? target : row?.provider;
  const errors = catalog.filter(
    (c) => c.error && (!current || current === c.source.split("/")[1]),
  );
  function actions(m: Model, compact = false) {
    return (
      <div className="actions">
        <Edit href={href(m)} name={m.name} compact={compact} />
        {m.explicit && (
          <Confirm
            compact={compact}
            title={"Delete the rule for " + m.name + "?"}
            label="Delete rule"
            busy={busy}
            action={() =>
              void run(async () => {
                await remove.mutateAsync({
                  name: m.provider,
                  params: { model: m.name },
                });
                if (!compact) location.replace("/models");
              }, "Rule removed. Default access restored.")
            }
          >
            This restores automatic access for {m.provider}. The model remains
            in the provider’s catalog.
          </Confirm>
        )}
      </div>
    );
  }
  function content() {
    if (view === "list")
      return (
        <Table
          label="models"
          rows={entries.filter((m) => !filter || m.provider === filter)}
          href="/models"
          add="Add rule"
          empty={query.isLoading ? "Loading models…" : "No models available."}
          tools={
            <>
              <select
                value={filter}
                aria-label="Filter by provider"
                onChange={(e) => setFilter(e.target.value)}
              >
                <option value="">All providers</option>
                {names.map((n) => (
                  <option key={n}>{n}</option>
                ))}
              </select>
              <button
                disabled={query.isFetching}
                onClick={() => void query.refetch()}
              >
                <RefreshCw />
                Refresh
              </button>
            </>
          }
          columns={[
            {
              label: "Model",
              value: (m) => m.name,
              render: (m) => (
                <>
                  <a href={href(m)}>{m.name}</a>
                  {m.defaults.length > 0 && (
                    <small>Default for {m.defaults.join(", ")}</small>
                  )}
                  {!m.visible && <small>Outside current catalog</small>}
                </>
              ),
            },
            { label: "Provider", value: (m) => m.provider },
            {
              label: "Access",
              value: (m) => (m.enabled ? "Enabled" : "Disabled"),
              render: (m) => (
                <span className={m.enabled ? "pill" : "pill off"}>
                  {m.enabled ? "Enabled" : "Disabled"}
                </span>
              ),
            },
            {
              label: "Rule",
              value: (m) => (m.explicit ? "Workspace" : "Automatic"),
            },
            { label: "Actions", render: (m) => actions(m, true) },
          ]}
        />
      );
    if (query.isLoading) return <p role="status">Loading models…</p>;
    if (view !== "add" && !row) return <Missing href="/models" />;
    if (view === "detail" && row)
      return (
        <Panel title={row.name}>
          <div className="record-head">
            <span className={row.enabled ? "pill" : "pill off"}>
              {row.enabled ? "Enabled" : "Disabled"}
            </span>
            {actions(row)}
          </div>
          <Facts
            items={[
              ["Provider", row.provider],
              [
                "Direct model ID",
                <code key="direct">
                  provider/{row.provider}/{row.name}
                </code>,
              ],
              ...(group
                ? [
                    [
                      "Pool model ID",
                      <code key="pool">
                        pool/{group}/{row.name}
                      </code>,
                    ] as [string, React.ReactNode],
                  ]
                : []),
              [
                "Connections",
                row.accounts.join(", ") || "Outside current catalog",
              ],
              ["Default for", row.defaults.join(", ") || "None reported"],
              ["Access rule", row.explicit ? "Workspace" : "Automatic"],
            ]}
          />
          <Features ctx={ctx} name={row.provider} model={row.name} />
        </Panel>
      );
    const choices = entries.filter(
      (m) => m.provider === target && m.visible && !m.explicit,
    );
    if (!names.length)
      return (
        <Panel title="No providers">
          <a href="/providers/add">Connect a provider</a> to discover models.
        </Panel>
      );
    return (
      <>
        {" "}
        {row && (
          <Features ctx={ctx} name={row.provider} model={row.name} edit />
        )}
        <Panel title={row?.name ?? "New access rule"}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const fields = new FormData(e.currentTarget);
              const name = row?.provider ?? target;
              const model = row?.name ?? String(fields.get("model"));
              void run(async () => {
                await save.mutateAsync({
                  name,
                  data: { model, enabled: fields.get("access") === "enabled" },
                });
                location.assign("/models/" + key(name, model));
              }, "Model access updated.");
            }}
          >
            {row ? (
              <label>
                Provider
                <input readOnly value={row.provider} />
              </label>
            ) : (
              <>
                <label>
                  Provider
                  <select
                    value={target}
                    onChange={(e) => setTarget(e.target.value)}
                  >
                    {names.map((n) => (
                      <option key={n}>{n}</option>
                    ))}
                  </select>
                </label>
                <label>
                  Model
                  <select name="model" required key={target} defaultValue="">
                    <option value="" disabled>
                      {choices.length
                        ? "Choose a model"
                        : "No models without rules"}
                    </option>
                    {choices.map((m) => (
                      <option key={m.name}>{m.name}</option>
                    ))}
                  </select>
                </label>
              </>
            )}
            <label>
              Access
              <select
                name="access"
                defaultValue={row?.enabled ? "enabled" : "disabled"}
              >
                <option value="enabled">Enabled</option>
                <option value="disabled">Disabled</option>
              </select>
            </label>
            <div className="actions wide">
              <a className="button" href={row ? href(row) : "/models"}>
                Cancel
              </a>
              <button
                className="primary"
                disabled={busy || (!row && !choices.length)}
              >
                Save rule
              </button>
            </div>
          </form>
        </Panel>
      </>
    );
  }
  return (
    <>
      {query.isError && (
        <p role="alert">
          Catalog refresh failed. Saved rules are still available.
        </p>
      )}
      {errors.map((c) => (
        <p role="alert" key={c.source}>
          <strong>{c.source.split("/")[1]}</strong>
          {" · "}
          {c.error === "catalog unavailable"
            ? "Check this connection’s credentials and endpoint."
            : c.error}
        </p>
      ))}
      {content()}
    </>
  );
}
export function Models({ view }: { view: View }) {
  const pages = {
    list: undefined,
    add: "Add model rule",
    detail: "Model details",
    edit: "Edit model rule",
  };
  const descriptions = {
    list: "Browse provider catalogs and manage model access.",
    add: "Choose a discovered model without an existing workspace rule.",
    edit: "Set access for this model across the selected provider.",
    detail: "Review availability and workspace access.",
  };
  return (
    <Workspace
      title="Models"
      page={pages[view]}
      description={descriptions[view]}
    >
      {(ctx) => <Body ctx={ctx} view={view} />}
    </Workspace>
  );
}
