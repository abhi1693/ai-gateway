"use client";

import type { Price } from "@/lib/api/generated";
import { format, units } from "@/components/registry/format";
import { usd } from "@/components/costs/shared";
import { terms } from "./pricing";

export function Rates({ rates }: Readonly<{ rates: Price[] }>) {
  if (!rates.length) return null;
  return (
    <dl className="cost-facts">
      {rates.map((p, i) => (
        <div key={i}>
          <dt>
            {format(p.medium ?? "text")} {p.direction.replace("_", " ")}
          </dt>
          <dd>
            {usd(p.usd)} / {units(p)}
            <small>{terms(p)}</small>
          </dd>
        </div>
      ))}
    </dl>
  );
}
