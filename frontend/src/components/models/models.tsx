"use client";

import { CatalogContent } from "@/components/registry/catalog-content";
import { ModelTabs } from "@/components/registry/model-tabs";
import { workspaceModelList } from "@/components/registry/catalog";
import type { View } from "@/components/resources/records";
import { Workspace } from "@/components/workspace/workspace";
import { ModelContent } from "./model-content";

export function Models({ view }: Readonly<{ view: View }>) {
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
          <ModelContent ctx={ctx} view={view} />
        )
      }
    </Workspace>
  );
}
