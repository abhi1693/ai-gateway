"use client";

import { Summary as CostSummary } from "../costs/shared";
import { terms } from "../costs/rates";
import { DetailHeader } from "@/ui/templates/detail";
import { ArrowUpRight } from "lucide-react";
import { Link, Badge } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import { Table } from "@/ui/organisms/table";
import { ProviderIcon } from "../connections";
import { groupHref } from "../provider-directory";
import { OpenPlayground } from "../playground/links";
import { modelKey } from "../model-link";
import {
  access,
  accounts,
  format,
  number,
  operations,
  page,
  providerName,
  reviewed,
  shortDate,
  units,
  usd,
  type CatalogContext,
  type Model,
  type Offer,
} from "./format";

export function External({
  href,
  children,
}: {
  href: string;
  children: React.ReactNode;
}) {
  return (
    <Link
      target="_blank"
      rel="noopener noreferrer"
      className="catalog-external"
      href={href}
    >
      {children}
      <ArrowUpRight aria-hidden />
    </Link>
  );
}
function Rates({ offer }: { offer: Offer }) {
  if (offer.channel === "subscription")
    return (
      <p>Subscription quota applies. Check usage on the provider account.</p>
    );
  const prices = offer.facts.prices ?? [];
  if (!prices.length)
    return (
      <p className="catalog-muted">
        No verified price. Check the provider’s documentation.
      </p>
    );
  return (
    <dl className="catalog-rates">
      {prices.map((p, i) => (
        <div key={i}>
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
function Availability({ ctx, offer }: { ctx: CatalogContext; offer: Offer }) {
  const listed = accounts(ctx, offer);
  if (!offer.implemented)
    return (
      <p className="catalog-muted">
        The provider offers this operation. AI Gateway has no compatible adapter
        for it yet.
      </p>
    );
  if (!ctx.workspace)
    return (
      <p className="catalog-muted">
        Open a workspace to check connected accounts and model access.
      </p>
    );
  if (!ctx.inventory) return null;
  if (
    !listed.length &&
    !ctx.workspace.provider_catalog.some((p) => p.id === offer.provider)
  )
    return (
      <p className="catalog-muted">
        This provider is disabled on this installation.
      </p>
    );
  if (!listed.length)
    return (
      <p className="catalog-muted">
        No matching model in the last workspace inventory.{" "}
        <Link href={groupHref(offer.provider)}>Manage accounts</Link> or{" "}
        <Link href="/models?view=workspace">check workspace models</Link>.
      </p>
    );
  return (
    <div className="catalog-listed">
      {listed.map((item) => (
        <div key={item.name + ":" + item.model}>
          <Link href={"/models/" + modelKey(item.name, item.model)}>
            {item.name}
          </Link>
          <Badge muted={!item.enabled}>
            {item.enabled ? "Enabled" : "Disabled"}
          </Badge>
          {item.enabled && (
            <span>
              {item.operations.map((op) => operations[op]).join(" · ")}
            </span>
          )}
          <small>Checked {shortDate(item.checked)}</small>
          {item.enabled && offer.facts.operation !== "decision" && (
            <OpenPlayground
              target={"provider/" + item.name + "/" + item.model}
              image={offer.facts.operation === "image" ? {} : undefined}
            />
          )}
        </div>
      ))}
    </div>
  );
}
const methodNames = {
  openai_images: "OpenAI Images",
  openai_responses_image: "Image tool via Responses",
  codex: "Image generation via Codex",
  openrouter_images: "OpenRouter Images",
  openai_hosted: "Hosted video rendering",
  video: "OpenRouter Video",
};
function durations(values: number[]) {
  return values.length > 3 && values.every((v, i) => v === values[0] + i)
    ? values[0] + "–" + values.at(-1) + " seconds"
    : values.join(", ") + " seconds";
}
function MediaPaths({ offer }: { offer: Offer }) {
  if (!offer.media.length) return null;
  return (
    <div className="catalog-workflows">
      <h4>Media through AI Gateway</h4>
      {offer.media.map((path) => (
        <div key={path.method}>
          <strong>{methodNames[path.method]}</strong>
          {path.method === "openai_hosted" && (
            <p>
              Opt-in rendering in a billed OpenAI container. This uses code to
              create the video.
            </p>
          )}
          {path.method === "video" && (
            <p>Requires video enabled on this account.</p>
          )}
          {path.method === "openrouter_images" && (
            <p>
              Reference limits depend on the account listing and upload limits.
              Masks are unavailable.
            </p>
          )}
          {path.image && (
            <>
              <p>
                {path.image.image_editing
                  ? "Editing available"
                  : "Generation only"}
                {path.image.image_references ? " · References" : ""}
                {path.image.image_mask ? " · Optional mask" : ""}
              </p>
              {path.image.image_sizes.length > 0 && (
                <p>Sizes · {path.image.image_sizes.join(", ")}</p>
              )}
              {path.image.image_qualities.length > 0 && (
                <p>Quality · {path.image.image_qualities.join(", ")}</p>
              )}
            </>
          )}
          {path.durations?.length ? <p>{durations(path.durations)}</p> : null}
          {path.ratios?.length ? <p>{path.ratios.join(" · ")}</p> : null}
        </div>
      ))}
    </div>
  );
}
function RetirementNotice({
  ctx,
  offer,
}: {
  ctx: CatalogContext;
  offer: Offer;
}) {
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

function PathDetails({ ctx, offer }: { ctx: CatalogContext; offer: Offer }) {
  const f = offer.facts;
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
        {f.status && <Badge muted>{f.status}</Badge>}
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
        </div>
        <div className="catalog-prices">
          <h4>Pricing</h4>
          <Rates offer={offer} />
          {f.notes && <p>{f.notes}</p>}
          <MediaPaths offer={offer} />
          <div className="catalog-source">
            <External href={offer.source}>Provider documentation</External>
            <small>Reviewed {reviewed(offer.reviewed)}</small>
            {Date.now() - Date.parse(offer.reviewed) > 30 * 86400_000 && (
              <Badge muted>Review due</Badge>
            )}
          </div>
        </div>
      </div>
      <div className="catalog-path-foot">
        <Availability ctx={ctx} offer={offer} />
      </div>
    </section>
  );
}
export function ActivityTable({
  ctx,
  offers,
}: {
  ctx: CatalogContext;
  offers: Offer[];
}) {
  if (!ctx.inventory) return null;
  const rows = offers.flatMap((offer) =>
    (ctx.inventory?.activity[offer.id] ?? []).map((value) => ({
      offer,
      value,
    })),
  );
  return (
    <section className="catalog-activity" id="workspace-performance">
      <h2>
        Workspace performance <small>Last 7 days · complete hours</small>
      </h2>
      {!rows.length ? (
        <p className="catalog-muted">
          No measured calls for these offerings in completed hours.
        </p>
      ) : (
        <Table
          compact
          label="workspace measurements"
          rows={rows}
          empty="No measured calls for these offerings in completed hours."
          columns={[
            {
              label: "Provider",
              value: (r) =>
                providerName(ctx, r.offer.provider) + " · " + access(r.offer),
            },
            { label: "Upstream ID", value: (r) => r.offer.upstream_id },
            {
              label: "Task",
              value: (r) =>
                operations[r.value.operation as keyof typeof operations] ??
                r.value.operation,
            },
            { label: "Role", value: (r) => r.value.role },
            { label: "Calls", value: (r) => r.value.calls },
            { label: "Succeeded", value: (r) => r.value.successes },
            {
              label: "Average",
              value: (r) => r.value.average_ms,
              render: (r) => number(r.value.average_ms) + " ms",
            },
            {
              label: "P95 estimate",
              value: (r) => r.value.p95_upper_ms ?? Infinity,
              render: (r) =>
                r.value.p95_upper_ms
                  ? "≤ " + number(r.value.p95_upper_ms) + " ms"
                  : "> 10 min",
            },
            {
              label: "Through",
              value: (r) => r.value.through,
              render: (r) => shortDate(r.value.through),
            },
          ]}
        />
      )}
    </section>
  );
}
export function ModelProfile({
  ctx,
  model,
}: {
  ctx: CatalogContext;
  model: Model;
}) {
  return (
    <>
      <DetailHeader
        back={{ href: page(ctx, "models"), label: "All models" }}
        title={model.name}
      >
        <code>{model.canonical_id}</code>
        {model.released && <span>Released {reviewed(model.released)}</span>}
      </DetailHeader>
      <CostSummary
        workspace={!!ctx.workspace}
        filters={{ canonical: model.id, group: "offering" }}
        limits={false}
      />
      <p className="catalog-intro">{model.description}</p>
      {ctx.workspace && (
        <p className="catalog-muted">
          Provider specifications are public. Jobs check your token, account
          limits and workspace rules before use.
        </p>
      )}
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
