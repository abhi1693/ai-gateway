"use client";

import { Link, Badge } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import { ProviderIcon } from "@/features/providers/provider-icon";
import {
  access,
  accounts,
  format,
  number,
  operations,
  page,
  providerName,
  reviewed,
  type CatalogContext,
  type Offer,
} from "./format";
import { External } from "./external";
import { Rates } from "./rates";
import { Availability } from "./availability";
import { durations } from "./profile";
import { MediaPaths } from "./media-paths";
import { RetirementNotice } from "./retirement-notice";
import { ProviderSpecifications } from "@/features/models/provider-specifications";

export function PathDetails({
  ctx,
  offer,
}: Readonly<{
  ctx: CatalogContext;
  offer: Offer;
}>) {
  const f = offer.facts;
  const status = offer.catalog?.status ?? f.status;
  const options: [string, boolean | null | undefined][] = [
    ["Reasoning", f.reasoning],
    ["Structured output", f.structured],
    ["Batch", f.batch],
    ["Image editing", f.edits],
    ["References", f.references],
    ["Mask", f.mask],
    ["Open weights", f.open_weights],
  ];
  const specs: [string, React.ReactNode][] = [
    ["Task", operations[f.operation]],
    ["Input", f.inputs.map(format).join(", ")],
    ["Output", f.outputs.map(format).join(", ")],
    ["API", f.protocols.join(", ")],
    ["Context", f.context && number(f.context) + " tokens"],
    ["Input limit", f.input_limit && number(f.input_limit) + " tokens"],
    ["Output limit", f.output_limit && number(f.output_limit) + " tokens"],
    ["Provider image limit", f.max_images && number(f.max_images)],
    [
      "Duration",
      f.durations?.length && !offer.media.length
        ? durations(f.durations)
        : null,
    ],
    ["Aspect ratios", !offer.media.length && f.ratios?.join(", ")],
    ["Vector dimensions", f.dimensions && number(f.dimensions)],
    ["Reasoning efforts", f.efforts?.join(", ")],
    ["Knowledge cutoff", f.knowledge],
    ["Region", f.region],
    [
      "Published support",
      options
        .filter(([, v]) => v === true)
        .map(([k]) => k)
        .join(", "),
    ],
    [
      "Unsupported",
      options
        .filter(([, v]) => v === false)
        .map(([k]) => k)
        .join(", "),
    ],
  ];
  return (
    <section className="catalog-path" id={"offer-" + offer.id}>
      <div className="catalog-path-head">
        <h3>
          <Link href={page(ctx, "providers", offer.provider)}>
            <ProviderIcon id={offer.provider} />
            {providerName(ctx, offer.provider)}
          </Link>{" "}
          <span>{access(offer)}</span>
        </h3>
        {status && <Badge muted>{status}</Badge>}
        <Badge muted={!offer.implemented}>
          {offer.implemented ? "Gateway supported" : "Reference only"}
        </Badge>
      </div>
      <RetirementNotice ctx={ctx} offer={offer} />
      <div className="catalog-columns">
        <div>
          <dl className="catalog-specs">
            <div>
              <dt>Upstream ID</dt>
              <dd>
                <CopyField
                  inline
                  label="Upstream ID"
                  value={offer.upstream_id}
                />
              </dd>
            </div>
            {specs.map(([k, v]) =>
              v ? (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd>{v}</dd>
                </div>
              ) : null,
            )}
          </dl>
          {offer.catalog && <ProviderSpecifications listing={offer.catalog} />}
        </div>
        <div className="catalog-prices">
          <h4>
            Pricing
            {offer.public_prices && (
              <small> · {offer.public_prices.source}</small>
            )}
          </h4>
          <Rates offer={offer} />
          {f.notes && <p>{f.notes}</p>}
          <MediaPaths offer={offer} />
          <div className="catalog-source">
            <External href={offer.source}>Provider documentation</External>
            <small>Reviewed {reviewed(offer.reviewed)}</small>
            {Date.now() - Date.parse(offer.reviewed) > 30 * 86_400_000 && (
              <Badge muted>Details may be outdated</Badge>
            )}
          </div>
        </div>
      </div>
      {offer.implemented && ctx.workspace && ctx.inventory && (
        <div className="catalog-path-foot">
          <Availability
            workspace={ctx.workspace}
            offer={offer}
            listed={accounts(ctx, offer)}
          />
        </div>
      )}
    </section>
  );
}
