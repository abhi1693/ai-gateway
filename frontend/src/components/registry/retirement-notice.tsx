"use client";

import { Link } from "@/ui/atoms";
import { page, reviewed, type CatalogContext, type Offer } from "./format";
import { External } from "./external";

export function RetirementNotice({
  ctx,
  offer,
}: Readonly<{
  ctx: CatalogContext;
  offer: Offer;
}>) {
  const notice = offer.facts.retirement;
  if (!notice) return null;
  return (
    <div className="catalog-retirement">
      <External href={notice.source}>
        Scheduled shutdown · {reviewed(notice.shutdown)}
      </External>
      {!!notice.replacements?.length && (
        <div>
          <span>Provider recommendations</span>
          {notice.replacements.map((id) => {
            const replacement = ctx.registry.models.find((m) =>
              m.offerings.some(
                (o) =>
                  o.provider === offer.provider &&
                  o.channel === offer.channel &&
                  o.upstream_id === id,
              ),
            );
            return replacement ? (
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
