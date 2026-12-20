"use client";
import { CatalogContent, ModelTabs, workspaceModelList } from "./registry";
import { visit, replacePage } from "@/lib/navigation";
import { modelKey as key } from "./model-link";
import { requestLink } from "./monitoring/links";
import { NewJob } from "./jobs/links";
import { Button, Link, Input, Select, Label } from "@/ui/atoms";

import { CopyField } from "@/ui/molecules/fields";
import { ModelInsights, MetadataForm, display, price } from "./model-insights";
import type { Insight, Quota } from "@/lib/api/generated";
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
  info?: Insight;
  quota?: Quota | null;
};
function href(row: Model) {
  return "/models/" + key(row.provider, row.name);
}
function Body({ ctx, view }: { ctx: Context; view: View }) {
  const { data, run, busy, options } = ctx;
  const query = useListModels({
    query: {
      refetchInterval: view === "list" || view === "detail" ? 300000 : false,
    },
  });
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
        info:
          sources[0]?.insights && Object.hasOwn(sources[0].insights, name)
            ? sources[0].insights[name]
            : undefined,
        quota: sources[0]?.quota,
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
        {!compact && m.info?.image_profile && m.enabled && m.visible && (
          <>
            <NewJob target={"provider/" + m.provider + "/" + m.name} image={{}}>
              Create image job
            </NewJob>
            {group && (
              <NewJob target={"pool/" + group + "/" + m.name} image={{}}>
                Use pool for image job
              </NewJob>
            )}
          </>
        )}
        <Edit href={href(m)} name={m.name} compact={compact} />
        {m.explicit && (
          <Confirm
            compact={compact}
            title={"Delete the rule for " + m.name + "?"}
            label="Delete rule"
            busy={busy}
            action={() =>
              run(async () => {
                await remove.mutateAsync({
                  name: m.provider,
                  params: { model: m.name },
                });
                if (!compact) replacePage("/models?view=workspace");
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
              <Select
                value={filter}
                aria-label="Filter by provider"
                onChange={(e) => setFilter(e.target.value)}
              >
                <option value="">All providers</option>
                {names.map((n) => (
                  <option key={n}>{n}</option>
                ))}
              </Select>
              <Button
                disabled={query.isFetching}
                onClick={() => void query.refetch()}
              >
                <RefreshCw />
                Refresh
              </Button>
            </>
          }
          columns={[
            {
              label: "Model",
              value: (m) => m.name,
              render: (m) => (
                <>
                  <Link href={href(m)}>{m.name}</Link>
                  {data.providers[m.provider]?.provider_id === "typesafe" && (
                    <small>Decision model</small>
                  )}
                  {m.defaults.length > 0 && (
                    <small>Default for {m.defaults.join(", ")}</small>
                  )}
                  {!!m.info?.stale.length && <small>Stale data</small>}
                  {!m.visible && <small>Outside current catalog</small>}
                </>
              ),
            },
            { label: "Provider account", value: (m) => m.provider },
            {
              label: "Context / input",
              value: (m) =>
                Number(m.info?.values.context ?? m.info?.values.input ?? -1),
              render: (m) =>
                display(m.info?.values.context ?? m.info?.values.input),
            },
            {
              label: "In / out per 1M",
              value: (m) => Number(m.info?.values.input_usd ?? -1),
              render: (m) => price(m.info),
            },
            {
              label: "Mean time · 24h",
              value: (m) => m.info?.windows["24h"]?.duration_ms ?? -1,
              render: (m) =>
                display(m.info?.windows["24h"]?.duration_ms, " ms"),
            },
            {
              label: "Success · 24h",
              value: (m) => m.info?.windows["24h"]?.success_pct ?? -1,
              render: (m) => display(m.info?.windows["24h"]?.success_pct, "%"),
            },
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
            {
              label: "Actions",
              rowAction: true,
              render: (m) => actions(m, true),
            },
          ]}
        />
      );
    if (query.isLoading) return <p role="status">Loading models…</p>;
    if (view !== "add" && !row)
      return <Missing href="/models?view=workspace" />;
    if (view === "detail" && row)
      return (
        <Panel title={row.name}>
          <Link
            href={requestLink({ model: row.name, connection: row.provider })}
          >
            View requests
          </Link>
          {row.info?.model_id && (
            <>
              {" "}
              ·{" "}
              <Link href={"/models/catalog/" + row.info.model_id}>
                Model specifications
              </Link>
            </>
          )}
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
                <CopyField
                  key="direct"
                  label="Route"
                  value={`provider/${row.provider}/${row.name}`}
                />,
              ],
              ...(group
                ? [
                    [
                      "Pool model ID",
                      <CopyField
                        key="pool"
                        label="Route"
                        value={`pool/${group}/${row.name}`}
                      />,
                    ] as [string, React.ReactNode],
                  ]
                : []),
              [
                "Provider accounts",
                row.accounts.join(", ") || "Outside current catalog",
              ],
              ["Default for", row.defaults.join(", ") || "None reported"],
              ["Access rule", row.explicit ? "Workspace" : "Automatic"],
            ]}
          />
          {row.info && <ModelInsights info={row.info} quota={row.quota} />}
          <h3>Workspace permissions</h3>
          <Features ctx={ctx} name={row.provider} model={row.name} />
        </Panel>
      );
    const choices = entries.filter(
      (m) => m.provider === target && m.visible && !m.explicit,
    );
    if (!names.length)
      return (
        <Panel title="No providers">
          <Link href="/providers/connections/add">Connect a provider</Link> to
          discover models.
        </Panel>
      );
    return (
      <>
        {" "}
        {row && (
          <Features ctx={ctx} name={row.provider} model={row.name} edit />
        )}
        {row?.info && (
          <MetadataForm
            ctx={ctx}
            provider={row.provider}
            model={row.name}
            info={row.info}
          />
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
                visit("/models/" + key(name, model));
              }, "Model access updated.");
            }}
          >
            {row ? (
              <Label>
                Provider
                <Input readOnly value={row.provider} />
              </Label>
            ) : (
              <>
                <Label>
                  Provider
                  <Select
                    value={target}
                    onChange={(e) => setTarget(e.target.value)}
                  >
                    {names.map((n) => (
                      <option key={n}>{n}</option>
                    ))}
                  </Select>
                </Label>
                <Label>
                  Model
                  <Select name="model" required key={target} defaultValue="">
                    <option value="" disabled>
                      {choices.length
                        ? "Choose a model"
                        : "No models without rules"}
                    </option>
                    {choices.map((m) => (
                      <option key={m.name}>{m.name}</option>
                    ))}
                  </Select>
                </Label>
              </>
            )}
            <Label>
              Access
              <Select
                name="access"
                defaultValue={row?.enabled ? "enabled" : "disabled"}
              >
                <option value="enabled">Enabled</option>
                <option value="disabled">Disabled</option>
              </Select>
            </Label>
            <div className="actions wide">
              <Link
                variant="secondary"
                href={row ? href(row) : "/models?view=workspace"}
              >
                Cancel
              </Link>
              <Button
                variant="primary"
                disabled={busy || (!row && !choices.length)}
              >
                Save rule
              </Button>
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
          {c.checked && "Showing the last saved catalog. "}
          {c.error === "catalog unavailable"
            ? "Check this provider account’s credentials and endpoint."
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
    list: undefined,
    add: "Choose a discovered model without an existing workspace rule.",
    edit: "Set access for this model across the selected provider.",
    detail: "Review availability and workspace access.",
  };
  return (
    <Workspace
      title="Models"
      action={view === "list" ? <ModelTabs /> : undefined}
      page={pages[view]}
      description={descriptions[view]}
    >
      {(ctx) =>
        view === "list" && !workspaceModelList() ? (
          <CatalogContent view="models" workspace={ctx.data} />
        ) : (
          <Body ctx={ctx} view={view} />
        )
      }
    </Workspace>
  );
}
