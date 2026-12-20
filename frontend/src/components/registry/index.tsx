"use client";

import { useEffect, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { Link, Select } from "@/ui/atoms";
import { Table } from "@/ui/organisms/table";
import {
  useGetModelRegistry,
  useGetWorkspaceCatalog,
  type WorkspaceInfo,
  type RegisteredProvider,
} from "@/lib/api/generated";
import { poll } from "@/lib/api/polling";
import { Account, Workspace } from "../workspace";
import { ProviderIcon } from "../connections";
import {
  groupHref,
  methodLabels,
  providerGroups,
  ProviderActions,
} from "../provider-directory";
import { Missing } from "../resources";
import {
  distinct,
  operations,
  page,
  shortDate,
  type CatalogContext,
} from "./format";
import { paths } from "./filters";
import { ModelTable } from "./model-table";
import { ActivityTable, External, ModelProfile } from "./profile";

const kinds = {
  direct: "Direct",
  host: "Inference host",
  gateway: "Gateway",
  local: "Self-hosted",
};
const methods = (provider: RegisteredProvider) =>
  provider.methods.map((m) => methodLabels[m]).join(" · ") || "Disabled here";
function offersFor(ctx: CatalogContext, id: string) {
  return ctx.registry.models
    .flatMap((m) => m.offerings)
    .filter((o) => o.provider === id);
}
function ProviderList({ ctx }: { ctx: CatalogContext }) {
  const [kind, choose] = useState("");
  const groups = ctx.workspace ? providerGroups(ctx.workspace) : [];
  const rows = ctx.registry.providers
    .filter((p) => !kind || kind === p.kind)
    .map((p) => {
      const offerings = offersFor(ctx, p.id);
      const models = ctx.registry.models.filter((m) =>
        m.offerings.some((o) => o.provider === p.id),
      );
      const group = groups.find((g) => g.id === p.id);
      return {
        ...p,
        models: models.length,
        tasks: distinct(
          offerings.flatMap(paths).map((p) => operations[p.operation]),
        ).sort(),
        group,
      };
    });
  return (
    <div className="catalog-providers">
      <Table
        label="providers"
        rows={rows}
        rowId={(p) => p.id}
        empty="No matching providers."
        tools={
          <Select
            value={kind}
            aria-label="Provider type"
            onChange={(e) => choose(e.target.value)}
          >
            <option value="">All provider types</option>
            {Object.entries(kinds).map(([k, label]) => (
              <option key={k} value={k}>
                {label}
              </option>
            ))}
          </Select>
        }
        columns={[
          {
            label: "Provider",
            value: (p) => p.name,
            render: (p) => (
              <Link
                className="catalog-brand"
                href={page(ctx, "providers", p.id)}
              >
                <ProviderIcon id={p.id} />
                {p.name}
              </Link>
            ),
          },
          { label: "Type", value: (p) => kinds[p.kind] },
          { label: "Sign-in", value: methods },
          {
            label: "Tasks",
            value: (p) => p.tasks.join(", "),
            render: (p) => (
              <span className="catalog-tasks">
                {p.tasks.length
                  ? p.tasks.join(", ")
                  : "Depends on your endpoint"}
              </span>
            ),
          },
          {
            label: "Models",
            value: (p) => p.models,
            render: (p) => (
              <Link href={page(ctx, "providers", p.id)}>
                {p.kind === "local" ? "Local catalog" : p.models}
              </Link>
            ),
          },
          ...(ctx.workspace
            ? [
                {
                  label: "Workspace",
                  value: (p: (typeof rows)[number]) =>
                    p.group?.accounts.length ?? 0,
                  render: (p: (typeof rows)[number]) =>
                    p.group ? (
                      <Link href={groupHref(p.id)}>
                        {p.group.accounts.length
                          ? p.group.accounts.length + " connected"
                          : "Add account"}
                      </Link>
                    ) : (
                      "—"
                    ),
                },
              ]
            : []),
        ]}
      />
    </div>
  );
}
function ProviderProfile({
  ctx,
  provider: p,
}: {
  ctx: CatalogContext;
  provider: RegisteredProvider;
}) {
  const offers = offersFor(ctx, p.id);
  const group =
    ctx.workspace && providerGroups(ctx.workspace).find((g) => g.id === p.id);
  return (
    <>
      <div className="catalog-heading">
        <h2 className="catalog-brand">
          <ProviderIcon id={p.id} />
          {p.name}
        </h2>
        {group && (
          <div className="catalog-account-actions">
            <Link href={groupHref(p.id)}>
              Manage accounts ({group.accounts.length})
            </Link>
            <ProviderActions group={group} />
          </div>
        )}
      </div>
      <p className="catalog-intro">{p.description}</p>
      <div className="catalog-sources">
        <span>{kinds[p.kind]}</span>
        <span>{methods(p)}</span>
        <External href={p.docs}>Documentation</External>
        <External href={p.homepage}>Website</External>
        {p.status && <External href={p.status}>Service status</External>}
      </div>
      {offers.length ? (
        <>
          <ModelTable ctx={ctx} provider={p.id} />
          <ActivityTable ctx={ctx} offers={offers} />
        </>
      ) : (
        <p className="catalog-local">
          Models come from the configured endpoint and stay private to its
          workspace.{" "}
          {ctx.workspace && (
            <Link href="/models?view=workspace">View workspace models</Link>
          )}
        </p>
      )}
    </>
  );
}

type View = "providers" | "provider" | "models" | "model";
export function CatalogContent({
  workspace,
  view,
}: {
  workspace?: WorkspaceInfo;
  view: View;
}) {
  const registry = useGetModelRegistry({ query: poll(300000) });
  const inventory = useGetWorkspaceCatalog({
    query: { enabled: !!workspace, ...poll(60000) },
  });
  const mismatch =
    !!workspace &&
    !!registry.data &&
    !!inventory.data &&
    registry.data.revision !== inventory.data.revision;
  const { refetch: reloadRegistry } = registry;
  const { refetch: reloadInventory } = inventory;
  useEffect(() => {
    if (mismatch) {
      void reloadRegistry();
      void reloadInventory();
    }
  }, [mismatch, reloadRegistry, reloadInventory]);
  if (!registry.data)
    return registry.isError ? (
      <p role="alert">
        The model catalog couldn’t be loaded. Try again in a moment.
      </p>
    ) : (
      <p role="status">Loading catalog…</p>
    );
  const ctx: CatalogContext = {
    registry: registry.data,
    workspace,
    inventory: workspace && !mismatch ? inventory.data : undefined,
  };
  const id = location.pathname.split("/").at(-1);
  const provider = ctx.registry.providers.find((p) => p.id === id);
  const model = ctx.registry.models.find((m) => m.id === id);
  const detail = view === "model" || view === "provider";
  const list = view === "model" ? "models" : "providers";
  return (
    <div className="catalog-view">
      {detail && (
        <Link className="catalog-back" href={page(ctx, list)}>
          <ArrowLeft />
          All {list}
        </Link>
      )}
      {workspace && (mismatch || inventory.isError || !inventory.data) && (
        <p role="status">
          {inventory.isError
            ? "Workspace availability couldn’t be checked."
            : "Checking workspace availability…"}
        </p>
      )}
      {registry.isError && (
        <p role="alert">
          Showing the last loaded catalog. The latest update failed.
        </p>
      )}
      {view === "providers" && <ProviderList ctx={ctx} />}
      {view === "models" && <ModelTable ctx={ctx} />}
      {view === "provider" &&
        (provider ? (
          <ProviderProfile ctx={ctx} provider={provider} />
        ) : (
          <Missing href={page(ctx, list)} />
        ))}
      {view === "model" &&
        (model ? (
          <ModelProfile ctx={ctx} model={model} />
        ) : (
          <Missing href={page(ctx, list)} />
        ))}
      <footer className="catalog-meta">
        Catalog updated {shortDate(ctx.registry.published)} ·{" "}
        {ctx.registry.revision.slice(0, 8)}
      </footer>
    </div>
  );
}

export function AccountCatalog({ view }: { view: View }) {
  const services = view === "providers" || view === "provider";
  return (
    <Account
      title={services ? "Providers" : "Models"}
      description={
        view === "providers"
          ? "Browse services and sign-in options before adding an account to a workspace."
          : view === "models"
            ? "Compare published model specifications. Access depends on the accounts and rules in each workspace."
            : undefined
      }
    >
      {() => <CatalogContent view={view} />}
    </Account>
  );
}
export function WorkspaceCatalogPage({
  view,
}: {
  view: Exclude<View, "models">;
}) {
  return (
    <Workspace
      title={view === "model" ? "Models" : "Provider accounts"}
      page={view === "model" ? undefined : "Provider catalog"}
    >
      {({ data }) => <CatalogContent view={view} workspace={data} />}
    </Workspace>
  );
}
export function workspaceModelList() {
  const params = new URLSearchParams(location.search);
  return params.has("provider") || params.get("view") === "workspace";
}
export function ModelTabs() {
  const privateView = workspaceModelList();
  return (
    <nav aria-label="Model views" className="catalog-tabs">
      <Link href="/models" aria-current={!privateView ? "page" : undefined}>
        Catalog
      </Link>
      <Link
        href="/models?view=workspace"
        aria-current={privateView ? "page" : undefined}
      >
        Workspace models
      </Link>
      <Link href="/providers">Browse providers</Link>
    </nav>
  );
}
