"use client";

import { Link } from "@/ui/atoms";
import type { CatalogDetails } from "@/lib/api/generated";
import { page, reviewed, type CatalogContext, type Offer } from "./format";
import { External } from "./external";

export function RetirementNotice({
  ctx,
  offer,
  listing = offer?.catalog ?? undefined,
}: Readonly<
  | { ctx: CatalogContext; offer: Offer; listing?: never }
  | { listing: CatalogDetails; ctx?: never; offer?: never }
>) {
  const notice = offer?.facts.retirement;
  const day = listing?.retirement ?? notice?.shutdown;
  const source = notice?.shutdown === day ? notice?.source : undefined;
  const replacements =
    listing?.retirement || listing?.replacements.length
      ? listing.replacements
      : notice?.replacements;
  const retired = listing?.status === "retired";
  if (
    !day &&
    !retired &&
    listing?.status !== "deprecated" &&
    !replacements?.length
  )
    return null;
  const title = retired ? "Retired" : day ? "Scheduled shutdown" : "Deprecated";
  const heading = title + (day ? " · " + reviewed(day) : "");
  return (
    <div className="catalog-retirement">
      {source ? (
        <External href={source}>{heading}</External>
      ) : (
        <strong>{heading}</strong>
      )}
      {!!replacements?.length && (
        <div>
          <span>Provider recommendations</span>
          {replacements.map((id) => {
            const replacement = ctx?.registry.models.find((m) =>
              m.offerings.some(
                (o) =>
                  o.provider === offer?.provider &&
                  o.channel === offer.channel &&
                  o.upstream_id === id,
              ),
            );
            return replacement && ctx ? (
              <Link key={id} href={page(ctx, "models", replacement.id)}>
                {replacement.name}
              </Link>
            ) : (
              <code key={id}>{id}</code>
            );
          })}
        </div>
      )}
    </div>
  );
}
