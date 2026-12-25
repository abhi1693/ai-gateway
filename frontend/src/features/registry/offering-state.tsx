"use client";

import { Badge } from "@/ui/atoms";
import type { CatalogContext } from "./format";
import { type Row, availability } from "./model-row";

export function OfferingState({
  ctx,
  row,
}: Readonly<{ ctx: CatalogContext; row: Row }>) {
  const state = availability(ctx, row);
  if (state === "Supported" || state === "Not listed" || state === "Checking")
    return <span className="catalog-muted">{state}</span>;
  return (
    <Badge muted={state === "Reference only" || state === "Disabled"}>
      {state}
    </Badge>
  );
}
