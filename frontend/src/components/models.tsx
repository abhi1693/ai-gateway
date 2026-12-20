"use client";
import { Summary as CostSummary } from "./costs/shared";
import { CatalogContent, ModelTabs, workspaceModelList } from "./registry";
import { visit, replacePage } from "@/lib/navigation";
import { modelKey as key } from "./model-link";
import { requestLink } from "./monitoring/links";
import { OpenPlayground } from "./playground/links";
import { DetailHeader, DetailSection, DetailList } from "@/ui/templates/detail";
import {
  getConnections,
  ProviderIcon,
  href as accountHref,
} from "./connections";
import { AccountLimits } from "./usage";
import { Badge, Button, Link, Input, Select, Label } from "@/ui/atoms";

import { CopyField } from "@/ui/molecules/fields";
import { ModelInsights, MetadataForm, display, price } from "./model-insights";
import { workspaceModels, href, type Model } from "./workspace-models";
import { Features } from "./features";
import { useState } from "react";
import { RefreshCw, Route } from "lucide-react";
import {
  Table,
  Confirm,
  Edit,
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

function Body({ ctx, view }: { ctx: Context; view: View }) {
  const { data, run, busy, options } = ctx;
  const query = useListModels(undefined, {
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
  const entries = workspaceModels(data, catalog, names);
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
    if (view === "detail" && row) {
      const account = getConnections(data).find((c) => c.name === row.provider);
      const direct = "provider/" + row.provider + "/" + row.name;
      const pooled = group && "pool/" + group + "/" + row.name;
      const policy = data.features[row.provider];
      const image =
        !!row.info?.image_profile &&
        (policy?.models?.[row.name]?.image_generation ??
          policy?.defaults?.image_generation ??
          data.feature_defaults.image_generation ??
          false);
      const canRun =
        row.enabled &&
        row.visible &&
        account?.id !== "typesafe" &&
        (image || row.info?.values.output_text !== false);
      return (
        <>
          <DetailHeader
            back={{ href: "/models?view=workspace", label: "Workspace models" }}
            icon={account && <ProviderIcon id={account.id} />}
            title={row.name}
            badge={
              <Badge muted={!row.enabled || !row.visible}>
                {!row.visible
                  ? "Outside current catalog"
                  : row.enabled
                    ? "Enabled"
                    : "Disabled"}
              </Badge>
            }
            actions={
              <>
                {canRun && (
                  <OpenPlayground
                    variant="primary"
                    target={direct}
                    image={image ? {} : undefined}
                  >
                    {image ? "Create image" : "Open Playground"}
                  </OpenPlayground>
                )}
                {actions(row)}
              </>
            }
          >
            {account ? (
              <Link href={accountHref(account)}>
                {account.brand} / {row.provider}
              </Link>
            ) : (
              row.provider
            )}
            <span>{row.explicit ? "Workspace rule" : "Automatic access"}</span>
            {!!row.defaults.length && <span>Default model</span>}
          </DetailHeader>
          {data.connection_ids?.[row.provider] && (
            <CostSummary
              filters={{
                connection: data.connection_ids[row.provider],
                model: row.name,
                group: "operation",
              }}
            />
          )}
          <div className="detail-layout">
            <div className="detail-stack">
              <DetailSection
                title="Model IDs"
                icon={Route}
                action={
                  canRun &&
                  image &&
                  pooled &&
                  group &&
                  data.pool_features[group]?.image_generation !== false && (
                    <OpenPlayground target={pooled} image={{}}>
                      Create image with pool
                    </OpenPlayground>
                  )
                }
              >
                <DetailList
                  items={[
                    [
                      "Direct model ID",
                      <CopyField
                        key="direct"
                        inline
                        label="direct model ID"
                        value={direct}
                      />,
                    ],
                    ...(pooled
                      ? [
                          [
                            "Pool model ID",
                            <CopyField
                              key="pool"
                              inline
                              label="pool model ID"
                              value={pooled}
                            />,
                          ] as [string, React.ReactNode],
                        ]
                      : []),
                  ]}
                />
                {!row.visible && (
                  <p className="detail-note">
                    This model is missing from the latest provider catalog.
                    Workspace access is {row.enabled ? "enabled" : "disabled"}.
                  </p>
                )}
              </DetailSection>
              <ModelInsights
                info={row.info}
                requests={requestLink({
                  model: row.name,
                  connection: row.provider,
                })}
              />
            </div>
            <div className="detail-stack">
              <Features ctx={ctx} name={row.provider} model={row.name} />
              {row.quota && (
                <AccountLimits
                  quota={row.quota}
                  subscription={row.info?.subscription ?? false}
                />
              )}
            </div>
          </div>
        </>
      );
    }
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
    detail: undefined,
  };
  return (
    <Workspace
      title="Models"
      action={view === "list" ? <ModelTabs /> : undefined}
      page={pages[view]}
      customHeader={view === "detail"}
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
