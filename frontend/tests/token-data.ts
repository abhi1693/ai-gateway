import type {
  Catalog,
  TokenInfo,
  TokenSecret,
  SetTokenStatus200,
  UpdateToken200,
  RevokeToken200,
} from "@/lib/api/generated";
import { token } from "./app-data";

export const created = token({
  id: "briefing",
  name: "Briefing",
  project: "_personal",
  policy: { period: "month" },
});
export function secret(item: TokenInfo): TokenSecret {
  return { id: item.id, token: "only-visible-once-" + item.id };
}
export function updated(item: TokenInfo): UpdateToken200 | SetTokenStatus200 {
  return { id: item.id };
}
export const revoked: RevokeToken200 = { revoked: true };
export const permitted: Catalog = {
  source: "codex/personal",
  models: {
    astra: "listed",
    original: "default",
    old: "hidden",
    deprecated: "disabled",
  },
};
