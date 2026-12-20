import { tokenState } from "./token-state";
import type { TokenInfo } from "@/lib/api/generated";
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
