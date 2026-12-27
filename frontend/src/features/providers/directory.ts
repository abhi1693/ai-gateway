import type { ProviderChoice, WorkspaceInfo } from "@/lib/api/generated";
import { getConnections, type Connection } from "./connections";

const methodLabels = {
  oauth: "OAuth",
  api_key: "API key",
  keyless: "No key",
};

export function authMethods(provider: Pick<ProviderChoice, "methods">) {
  return provider.methods.filter(
    (m) => m !== "keyless" || !provider.methods.includes("api_key"),
  );
}

export function authLabel(
  provider: Pick<ProviderChoice, "methods">,
  method: keyof typeof methodLabels,
) {
  return method === "api_key" && provider.methods.includes("keyless")
    ? "API key optional"
    : methodLabels[method];
}

export const base = "/providers/connections";

export const connectHref = (id: string) =>
  base + "/add?provider=" + encodeURIComponent(id);

export const groupHref = (id: string) =>
  base + "?provider=" + encodeURIComponent(id);

export type Group = {
  id: string;
  name: string;
  choice?: ProviderChoice;
  accounts: Connection[];
};

export function providerGroups(data: WorkspaceInfo) {
  const groups = new Map<string, Group>();
  for (const choice of data.provider_catalog) {
    groups.set(choice.id, {
      id: choice.id,
      name: choice.name,
      choice,
      accounts: [],
    });
  }
  // A connected account can outlive the operator's catalog entry.
  for (const account of getConnections(data)) {
    const group = groups.get(account.id) ?? {
      id: account.id,
      name: account.brand,
      accounts: [] as Connection[],
    };
    group.accounts.push(account);
    groups.set(account.id, group);
  }
  return [...groups.values()].sort((a, b) => a.name.localeCompare(b.name));
}

export function methodDescription(
  provider: ProviderChoice,
  method: keyof typeof methodLabels,
) {
  if (method === "keyless") return "Connect without a credential";
  if (method === "api_key") return "Use an API key over HTTPS";
  return provider.oauth_description ?? "Sign in with " + provider.name;
}
