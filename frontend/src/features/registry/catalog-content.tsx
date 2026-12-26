"use client";
import { ErrorToast } from "@/ui/organisms/notifications";

import { useEffect } from "react";
import {
  useGetAccountLocalModels,
  useGetModelRegistry,
  useGetWorkspaceCatalog,
  type WorkspaceInfo,
  type RegisteredProvider,
} from "@/lib/api/generated";
import { poll } from "@/lib/api/polling";
import { Missing } from "@/features/resources/missing";
import { page, shortDate, type CatalogContext } from "./format";
import { ModelTable } from "./model-table";
import { ModelProfile } from "./model-profile";
import { ProviderList } from "./provider-list";
import { ProviderProfile } from "./provider-profile";
import type { View } from "./catalog";

export function CatalogContent({
  workspace,
  view,
}: Readonly<{
  workspace?: WorkspaceInfo;
  view: View;
}>) {
  const registry = useGetModelRegistry({ query: poll(300000) });
  const id =
    typeof window !== "undefined"
      ? location.pathname.split("/").at(-1)
      : undefined;
  const provider = registry.data?.providers.find((p) => p.id === id);
  const includeLocal =
    !workspace &&
    (view === "models" ||
      view === "providers" ||
      (view === "provider" && provider?.kind === "local"));
  const local = useGetAccountLocalModels({
    query: { enabled: includeLocal, ...poll(60000) },
  });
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
      <output className="status-block">Loading catalog…</output>
    );
  const currentInventory = workspace && !mismatch ? inventory.data : undefined;
  const standaloneModels = includeLocal ? local.data : undefined;
  const ctx: CatalogContext = {
    registry: registry.data,
    workspace,
    inventory: currentInventory,
    localModels: workspace ? currentInventory?.local_models : standaloneModels,
  };
  return (
    <div className="catalog-view">
      {includeLocal && local.isPending && (
        <output className="status-block">Checking self-hosted models…</output>
      )}
      {includeLocal && local.isError && (
        <ErrorToast message="Couldn’t refresh self-hosted models from your workspaces." />
      )}
      {workspace &&
        (mismatch || inventory.isError || !inventory.data) &&
        (inventory.isError ? (
          <ErrorToast message="Workspace availability couldn’t be checked." />
        ) : (
          <output className="status-block">
            Checking workspace availability…
          </output>
        ))}
      {registry.isError && (
        <ErrorToast message="Showing the last loaded catalog. The latest update failed." />
      )}
      <CatalogView view={view} ctx={ctx} provider={provider} id={id} />
      <footer className="catalog-meta">
        Catalog updated {shortDate(ctx.registry.published)}
      </footer>
    </div>
  );
}

function CatalogView({
  view,
  ctx,
  provider,
  id,
}: Readonly<{
  view: View;
  ctx: CatalogContext;
  provider?: RegisteredProvider;
  id?: string;
}>) {
  switch (view) {
    case "providers":
      return <ProviderList ctx={ctx} />;
    case "models":
      return <ModelTable ctx={ctx} />;
    case "provider":
      return provider ? (
        <ProviderProfile ctx={ctx} provider={provider} />
      ) : (
        <Missing href={page(ctx, "providers")} />
      );
    case "model": {
      const model = ctx.registry.models.find((m) => m.id === id);
      return model ? (
        <ModelProfile ctx={ctx} model={model} />
      ) : (
        <Missing href={page(ctx, "models")} />
      );
    }
  }
}
