"use client";

import { Workspace } from "@/components/workspace/workspace";
import type { View } from "./catalog";
import { CatalogContent } from "./catalog-content";

export function WorkspaceCatalogPage({
  view,
}: Readonly<{
  view: Exclude<View, "models">;
}>) {
  return (
    <Workspace
      customHeader={view === "model" || view === "provider"}
      title={view === "model" ? "Models" : "Provider accounts"}
      page={view === "model" ? undefined : "Provider catalog"}
    >
      {({ data }) => <CatalogContent view={view} workspace={data} />}
    </Workspace>
  );
}
