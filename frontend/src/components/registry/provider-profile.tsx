"use client";

import { Summary as CostSummary } from "@/components/costs/summary";
import { DetailHeader } from "@/ui/templates/detail";
import { ProviderModels } from "@/components/providers/provider-models";
import { Link } from "@/ui/atoms";
import type { RegisteredProvider } from "@/lib/api/generated";
import { ProviderIcon } from "@/components/providers/provider-icon";
import { groupHref, providerGroups } from "@/components/providers/directory";
import { ProviderActions } from "@/components/providers/provider-actions";
import { page, type CatalogContext } from "./format";
import { ModelTable } from "./model-table";
import { ActivityTable } from "./activity-table";
import { External } from "./external";
import { kinds, methods, offersFor } from "./catalog";

export function ProviderProfile({
  ctx,
  provider: p,
}: {
  ctx: CatalogContext;
  provider: RegisteredProvider;
}) {
  const offers = offersFor(ctx, p.id);
  const hasLocal = ctx.localModels?.some((m) => m.provider === p.id);
  const group =
    ctx.workspace && providerGroups(ctx.workspace).find((g) => g.id === p.id);
  return (
    <>
      <DetailHeader
        back={{ href: page(ctx, "providers"), label: "All providers" }}
        title={p.name}
        icon={<ProviderIcon id={p.id} />}
        actions={
          group && (
            <>
              {!!group.accounts.length && (
                <Link href={groupHref(p.id)}>
                  Manage accounts ({group.accounts.length})
                </Link>
              )}
              <ProviderActions group={group} />
            </>
          )
        }
      >
        <span>{kinds[p.kind]}</span>
        <span>{methods(p)}</span>
      </DetailHeader>
      <CostSummary
        workspace={!!ctx.workspace}
        filters={{ provider: p.id, group: "model" }}
        showTop
      />
      <p className="catalog-intro">{p.description}</p>
      <div className="catalog-sources">
        <External href={p.docs}>Documentation</External>
        <External href={p.homepage}>Website</External>
        {p.status && <External href={p.status}>Service status</External>}
      </div>
      {offers.length || (!ctx.workspace && hasLocal) ? (
        <>
          <ModelTable ctx={ctx} provider={p.id} />
          <ActivityTable ctx={ctx} offers={offers} />
        </>
      ) : ctx.workspace && group?.accounts.length ? (
        <ProviderModels accounts={group.accounts} data={ctx.workspace} />
      ) : (
        <p className="catalog-local">
          Models appear here after a successful inventory refresh in a workspace
          you own.{" "}
          {ctx.workspace && (
            <Link href="/models?view=workspace">View workspace models</Link>
          )}
        </p>
      )}
    </>
  );
}
