import type { RegisteredProvider } from "@/lib/api/generated";
import { authMethods, authLabel } from "@/components/providers/directory";
import type { CatalogContext } from "./format";

export const kinds = {
  direct: "Direct",
  host: "Inference host",
  gateway: "Gateway",
  local: "Self-hosted",
};

export const methods = (provider: RegisteredProvider) =>
  authMethods(provider)
    .map((m) => authLabel(provider, m))
    .join(" · ") || "Disabled here";

export function offersFor(ctx: CatalogContext, id: string) {
  return ctx.registry.models
    .flatMap((m) => m.offerings)
    .filter((o) => o.provider === id);
}

export type View = "providers" | "provider" | "models" | "model";

export function workspaceModelList() {
  const params = new URLSearchParams(location.search);
  return params.has("provider") || params.get("view") === "workspace";
}
