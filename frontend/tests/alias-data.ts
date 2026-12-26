import type {
  Alias,
  AliasTarget,
  Result,
  PlaygroundTarget,
  WorkspaceInfo,
} from "@/lib/api/generated";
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
    targets: [
      {
        ...primary,
        weight:
          draft.strategy && draft.strategy !== "weighted_round_robin" ? 1 : 3,
      },
      secondary,
    ],
    ...draft,
  };
}

export const targets: PlaygroundTarget[] = [
  { id: "route", is_alias: true, owned_by: "router" },
  { id: "personal/astra", is_alias: false, owned_by: "personal" },
];

export function result(fields: Partial<Result> = {}): Result {
  return {
    executed: true,
    status: 200,
    accepted: true,
    elapsed_ms: 20,
    ...fields,
  };
}
