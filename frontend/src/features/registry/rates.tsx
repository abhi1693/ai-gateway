"use client";

import { rateKey, terms } from "@/features/costs/rates/pricing";
import { format, pricesFor, units, usd, type Offer } from "./format";

export function Rates({ offer }: Readonly<{ offer: Offer }>) {
  if (offer.channel === "subscription")
    return (
      <p>Subscription quota applies. Check usage on the provider account.</p>
    );
  const prices = pricesFor(offer);
  if (!prices.length)
    return (
      <p className="catalog-muted">
        No verified price. Check the provider’s documentation.
      </p>
    );
  return (
    <dl className="catalog-rates">
      {prices.map((p) => (
        <div key={rateKey(p)}>
          <dt>
            {format(p.medium ?? "text")} {p.direction.replace("_", " ")}
          </dt>
          <dd>
            {usd(p.usd)}{" "}
            <small>
              / {units(p)}
              {p.variable ? " · variable" : ""}
              {terms(p) && " · " + terms(p)}
            </small>
          </dd>
        </div>
      ))}
    </dl>
  );
}
