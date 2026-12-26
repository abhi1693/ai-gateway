import type { Alias, AliasTarget, WorkspaceInfo } from "@/lib/api/generated";
import { oauthAccount } from "./app-data";

export const primary: AliasTarget = {
  connection: "main",
  model: "vendor/chat",
  weight: 3,
};
export const secondary: AliasTarget = {
  connection: "personal",
  model: "astra",
  weight: 1,
};

export function configureAlias(
  data: WorkspaceInfo,
  draft: Partial<Alias> = {},
) {
  data.providers.main = oauthAccount("openai");
  data.aliases.route = {
    strategy: "weighted_round_robin",
    targets: [primary, secondary],
    ...draft,
  };
}
