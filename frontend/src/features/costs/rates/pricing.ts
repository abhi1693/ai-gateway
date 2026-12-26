import { fieldText } from "@/lib/field-value";
import type { Price } from "@/lib/api/generated";

export type Medium = NonNullable<Price["medium"]>;

export type Unit = NonNullable<Price["unit"]>;

export type Direction = Price["direction"];

// The registry enforces uniqueness by unit, direction and price selectors.
export function rateKey(p: Price) {
  return JSON.stringify([
    p.medium,
    p.unit,
    p.direction,
    p.starts,
    p.ends,
    p.min_context,
    p.max_context,
    p.tier,
    p.quality,
    p.resolution,
  ]);
}

export const terms = (p: Price) =>
  [
    p.starts && "From " + p.starts,
    p.ends && "Before " + p.ends,
    p.min_context != null && "≥ " + p.min_context + " input tokens",
    p.max_context != null && "≤ " + p.max_context + " input tokens",
    p.tier && "Tier " + p.tier,
    p.resolution,
    p.quality,
  ]
    .filter(Boolean)
    .join(" · ");

export function readRates(f: FormData): Price[] {
  const values = (key: string, i: number) =>
    fieldText(f.getAll("rate-" + key)[i]).trim();
  return f.getAll("rate-medium").map((_, i) => {
    const p: Price = {
      medium: values("medium", i) as Medium,
      direction: values("direction", i) as Direction,
      unit: values("unit", i) as Unit,
      usd: Number(values("usd", i)),
    };
    for (const k of [
      "starts",
      "ends",
      "tier",
      "resolution",
      "quality",
    ] as const)
      if (values(k, i)) p[k] = values(k, i);
    for (const k of ["min_context", "max_context"] as const)
      if (values(k, i)) p[k] = Number(values(k, i));
    return p;
  });
}
