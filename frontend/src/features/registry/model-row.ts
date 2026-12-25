import type { LocalModel } from "@/lib/api/generated";
import type { Path, MatchingOffer } from "./filters";
import type { CatalogContext } from "./format";

export type Row = {
  id: string;
  name: string;
  href: string;
  subtitle: string;
  family?: string | null;
  creator?: string;
  providers: string[];
  paths: Path[];
  context: number;
  offerings: MatchingOffer[];
  local?: LocalModel;
};

export function availability(ctx: CatalogContext, row: Row) {
  if (row.local) return row.local.enabled ? "Enabled" : "Disabled";
  if (ctx.workspace && !ctx.inventory) return "Checking";
  const enabled = row.offerings
    .flatMap((o) => o.listed)
    .filter((a) => a.enabled).length;
  if (enabled) return enabled + " enabled";
  if (row.offerings.some((o) => o.listed.length)) return "Disabled";
  if (!row.offerings.some((o) => o.implemented)) return "Reference only";
  return ctx.workspace ? "Not listed" : "Supported";
}
