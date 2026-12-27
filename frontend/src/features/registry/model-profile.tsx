"use client";

import { organizationHref } from "@/lib/navigation";
import { Summary as CostSummary } from "@/features/costs/summary";
import { DetailHeader } from "@/ui/organisms/detail";
import { Link } from "@/ui/atoms";
import { ModelIcon, ProviderIcon } from "@/features/providers/provider-icon";
import {
  access,
  page,
  providerName,
  reviewed,
  type CatalogContext,
  type Model,
} from "./format";
import { PathDetails } from "./path-details";
import { ActivityTable } from "./activity-table";

export function ModelProfile({
  ctx,
  model,
}: Readonly<{
  ctx: CatalogContext;
  model: Model;
}>) {
  return (
    <>
      <DetailHeader
        back={{ href: page(ctx, "models"), label: "All models" }}
        title={model.name}
        icon={<ModelIcon creator={model.creator} />}
      >
        <code>{model.canonical_id}</code>
        {model.family && <span>Family · {model.family}</span>}
        {model.released && <span>Released {reviewed(model.released)}</span>}
        {!ctx.workspace && model.offerings.some((o) => o.implemented) && (
          <Link href={organizationHref("/workspaces")}>
            Open a workspace to check access
          </Link>
        )}
      </DetailHeader>
      <CostSummary
        workspace={!!ctx.workspace}
        filters={{ canonical: model.id, group: "offering" }}
        limits={false}
      />
      <p className="catalog-intro">{model.description}</p>
      {(model.offerings.length > 1 || ctx.inventory) && (
        <nav aria-label="Jump to listing" className="catalog-jumps">
          {model.offerings.length > 1 &&
            model.offerings.map((offer) => (
              <Link key={offer.id} href={"#offer-" + offer.id}>
                <ProviderIcon id={offer.provider} />
                {providerName(ctx, offer.provider)} · {access(offer)}
              </Link>
            ))}
          {ctx.inventory && (
            <Link href="#workspace-performance">Workspace performance</Link>
          )}
        </nav>
      )}
      {model.offerings.map((offer) => (
        <PathDetails key={offer.id} ctx={ctx} offer={offer} />
      ))}
      <ActivityTable ctx={ctx} offers={model.offerings} />
    </>
  );
}
