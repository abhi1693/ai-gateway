import { tokenState } from "@/lib/token-state";
import {
  type TokenInfo,
  getListPlaygroundTargetsQueryKey,
  useListPlaygroundTargets,
} from "@/lib/api/generated";
import type { Context } from "../workspace/context";
import { ApiError } from "@/lib/api/request";

export function newKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
    n.toString(16).padStart(2, "0"),
  ).join("");
}

export function availableTokens(tokens: TokenInfo[]) {
  const now = Math.floor(Date.now() / 1000);
  return tokens.filter((token) =>
    ["Active", "Awaiting usage"].includes(tokenState(token, now)),
  );
}

export function problem(error: unknown) {
  return error instanceof ApiError
    ? error.message
    : "Could not reach AI Gateway. Try again.";
}

// Playground and alias comparisons must use the same live, token-scoped
// catalog. A public offering alone never grants permission to invoke a model.
export function useTargetCatalog(
  ctx: Context,
  token: string,
  output?: string,
  source?: string,
) {
  const { tokens, owner, revision } = ctx.data;
  function mediaOptions() {
    if (output === "image") return { image: true };
    return output === "video" ? { video: true } : {};
  }
  const list = {
    revision,
    token_id: token,
    ...(source ? { source } : {}),
    ...(output === "transcription" ? { transcription: true } : {}),
    ...(output === "speech" ? { speech: true } : {}),
    ...mediaOptions(),
  };
  return useListPlaygroundTargets(list, {
    query: {
      enabled: availableTokens(tokens).some((t) => t.id === token),
      queryKey: [...getListPlaygroundTargetsQueryKey(list), owner],
    },
  });
}
