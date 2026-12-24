"use client";

import { Account } from "@/components/workspace/account";
import type { View } from "./catalog";
import { CatalogContent } from "./catalog-content";

export function AccountCatalog({ view }: Readonly<{ view: View }>) {
  const services = view === "providers" || view === "provider";
  function catalogDescription() {
    if (view === "providers")
      return "Browse services and sign-in options before adding an account to a workspace.";
    return view === "models"
      ? "Browse published models and self-hosted models from your workspaces."
      : undefined;
  }
  return (
    <Account
      customHeader={view === "model" || view === "provider"}
      title={services ? "Providers" : "Models"}
      description={catalogDescription()}
    >
      {() => <CatalogContent view={view} />}
    </Account>
  );
}
