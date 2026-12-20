"use client";

import { useState } from "react";
import { SlidersHorizontal, ArrowRight } from "lucide-react";
import { workspaceHref } from "@/lib/navigation";
import type { LocalModel } from "@/lib/api/generated";
import { Button, Badge, Link, Select, Label } from "@/ui/atoms";
import { Table } from "@/ui/organisms/table";
import { ProviderIcon } from "../connections";
import { modelKey } from "../model-link";
import {
  blank,
  features,
  localPath,
  match,
  matchLocal,
  paths,
  type Path,
  type MatchingOffer,
  type Filter,
} from "./filters";
import {
  distinct,
  format,
  media,
  number,
  operations,
  page,
  providerName,
  shortDate,
  textRate,
  usd,
  units,
  type CatalogContext,
} from "./format";

type Row = {
  id: string;
  name: string;
  href: string;
  subtitle: string;
  family?: string | null;
  providers: string[];
  paths: Path[];
  context: number;
  offerings: MatchingOffer[];
  local?: LocalModel;
};

function localRow(ctx: CatalogContext, local: LocalModel): Row {
  const key = modelKey(local.account, local.model);
  return {
    id: local.workspace_id + "/" + key,
    name: local.model,
    href: workspaceHref(local.workspace_id, "/models/" + key),
    subtitle: ctx.workspace
      ? local.account
      : local.workspace + " · " + local.account,
    providers: [local.provider],
    paths: [localPath(local)],
    context: local.context ?? 0,
    offerings: [],
    local,
  };
}
function rate(o: MatchingOffer) {
  if (!o.matches.some((p) => p.operation === o.facts.operation)) return;
  const { operation, prices = [] } = o.facts;
  if (!prices.length) return;
  if (
    operation === "chat" ||
    operation === "embedding" ||
    operation === "decision"
  ) {
    const input = textRate(o, "input"),
      output = textRate(o, "output");
    if (input)
      return {
        amount:
          usd(input.usd) +
          (output ? " / " + usd(output.usd) : "") +
          (input.variable || output?.variable ? "*" : ""),
        unit: output ? "in / out per 1M tokens" : "per 1M input tokens",
      };
  }
  const primary =
    prices.find(
      (p) =>
        (operation === "audio" || operation === "realtime") &&
        p.medium === "audio" &&
        p.direction === "output",
    ) ??
    prices.find((p) => p.medium === "audio" && operation === "transcription") ??
    prices.find((p) => p.direction === "output") ??
    prices[0];
  const unit = units(primary);
  const amount = usd(primary.usd) + (primary.variable ? "*" : "");
  return {
    amount,
    unit:
      unit === "1M tokens"
        ? "per 1M " +
          (primary.medium ?? "text") +
          " " +
          primary.direction +
          " tokens"
        : "per " + unit,
  };
}
function PricePair({ offers }: { offers: MatchingOffer[] }) {
  const api = offers.filter((o) => o.channel === "api");
  if (!api.length) return <>Subscription</>;
  const known = api.flatMap((o) => {
    const v = rate(o);
    return v ? [v] : [];
  });
  if (!known.length) return <>—</>;
  const prices = distinct(known.map((v) => v.amount + v.unit));
  if (prices.length > 1) return <>Varies by listing</>;
  return (
    <span className="catalog-rate">
      {known[0].amount}
      <small>
        {known[0].unit}
        {known.length !== api.length ? " · partial" : ""}
      </small>
    </span>
  );
}
function cap(offers: MatchingOffer[]) {
  return Math.max(
    ...offers.map((o) =>
      o.matches.some((p) => p.operation === o.facts.operation)
        ? (o.facts.context ?? 0)
        : 0,
    ),
  );
}
function availability(ctx: CatalogContext, row: Row) {
  if (row.local) return row.local.enabled ? "Enabled" : "Disabled";
  if (ctx.workspace && !ctx.inventory) return "Checking";
  const enabled = row.offerings
    .flatMap((o) => o.listed)
    .filter((a) => a.enabled).length;
  if (enabled) return enabled + " enabled";
  if (row.offerings.some((o) => o.listed.length)) return "Disabled";
  if (!row.offerings.some((o) => o.implemented)) return "Reference only";
  return ctx.workspace ? "Not listed" : "Supported";
}
function OfferingState({ ctx, row }: { ctx: CatalogContext; row: Row }) {
  const state = availability(ctx, row);
  if (state === "Supported" || state === "Not listed" || state === "Checking")
    return <span className="catalog-muted">{state}</span>;
  return (
    <Badge muted={state === "Reference only" || state === "Disabled"}>
      {state}
    </Badge>
  );
}
export function ModelTable({
  ctx,
  provider,
}: {
  ctx: CatalogContext;
  provider?: string;
}) {
  const [filters, setFilters] = useState<Filter>({
    ...blank,
    service: provider ?? "",
  });
  const [expanded, expand] = useState(false);
  const { task, input, output, scope, feature } = filters;
  const extra = [input, output, feature].filter(Boolean).length;

  function update(field: keyof Filter, value: string) {
    setFilters((f) => ({ ...f, [field]: value }));
  }
  const local = (ctx.localModels ?? []).filter(
    (m) => !provider || m.provider === provider,
  );
  const rows = local
    .filter((m) => matchLocal(m, filters))
    .map((m) => localRow(ctx, m));
  for (const model of ctx.registry.models) {
    const offers = model.offerings.flatMap((o) => match(ctx, o, filters));
    if (offers.length)
      rows.push({
        id: model.id,
        name: model.name,
        family: model.family,
        href: page(ctx, "models", model.id),
        subtitle: model.canonical_id,
        offerings: offers,
        providers: distinct(offers.map((o) => o.provider)),
        paths: offers.flatMap((o) => o.matches),
        context: cap(offers),
      });
  }
  const all = ctx.registry.models
    .flatMap((m) => m.offerings)
    .filter((o) => !provider || o.provider === provider);
  const availablePaths = [...all.flatMap(paths), ...local.map(localPath)];
  const choices = (key: "inputs" | "outputs") =>
    media(availablePaths.flatMap((p) => p[key])).sort();
  const reset = () => setFilters({ ...blank, service: provider ?? "" });
  const filtered = Object.entries(filters).some(
    ([k, v]) => v && !(k === "service" && provider),
  );
  return (
    <div className="catalog-results">
      <Table
        label="models"
        rows={rows}
        rowId={(r) => r.id}
        empty="No matching models. Try a different provider or capability."
        summary={(total, clearSearch) => (
          <>
            <div className="catalog-result-head">
              <h2>
                {total} {total === 1 ? "model" : "models"}
              </h2>
              {(filtered || clearSearch) && (
                <Button
                  variant="quiet"
                  onClick={() => {
                    reset();
                    clearSearch?.();
                  }}
                >
                  Clear filters
                </Button>
              )}
            </div>
            {expanded && (
              <div className="catalog-refine" id="catalog-filter-panel">
                {(["input", "output"] as const).map((direction) => (
                  <Label key={direction}>
                    {direction === "input" ? "Input" : "Output"}
                    <Select
                      value={filters[direction]}
                      onChange={(e) => update(direction, e.target.value)}
                    >
                      <option value="">Any format</option>
                      {choices(
                        direction === "input" ? "inputs" : "outputs",
                      ).map((v) => (
                        <option key={v} value={v}>
                          {format(v)}
                        </option>
                      ))}
                    </Select>
                  </Label>
                ))}
                <Label>
                  Capability
                  <Select
                    value={feature}
                    onChange={(e) => update("feature", e.target.value)}
                  >
                    <option value="">Any capability</option>
                    {Object.entries(features).map(([key, value]) => (
                      <option value={key} key={key}>
                        {value}
                      </option>
                    ))}
                  </Select>
                </Label>
              </div>
            )}
          </>
        )}
        tools={
          <>
            {!provider && (
              <Select
                aria-label="Catalog provider"
                value={filters.service}
                onChange={(e) => update("service", e.target.value)}
              >
                <option value="">All providers</option>
                {ctx.registry.providers
                  .filter(
                    (p) =>
                      all.some((o) => o.provider === p.id) ||
                      local.some((m) => m.provider === p.id),
                  )
                  .map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
              </Select>
            )}
            <Select
              aria-label="Model task"
              value={task}
              onChange={(e) => update("task", e.target.value)}
            >
              <option value="">All tasks</option>
              {Object.entries(operations)
                .filter(([op]) =>
                  availablePaths.some((p) => p.operation === op),
                )
                .sort((a, b) => a[1].localeCompare(b[1]))
                .map(([op, label]) => (
                  <option key={op} value={op}>
                    {label}
                  </option>
                ))}
            </Select>
            <Select
              aria-label="Availability"
              value={scope}
              onChange={(e) => update("scope", e.target.value)}
            >
              <option value="">All access</option>
              {ctx.workspace && <option value="workspace">Enabled here</option>}
              <option value="supported">Gateway supported</option>
              {!!local.length && <option value="local">Self-hosted</option>}
              <option value="api">API</option>
              <option value="subscription">Subscription</option>
            </Select>
            <Button
              aria-expanded={expanded}
              aria-controls="catalog-filter-panel"
              onClick={() => expand(!expanded)}
            >
              <SlidersHorizontal />
              Filters{extra ? ` (${extra})` : ""}
            </Button>
          </>
        }
        columns={[
          {
            label: "Model",
            value: (m) =>
              [
                m.name,
                m.subtitle,
                m.family,
                ...m.offerings.map((o) => o.upstream_id),
              ].join(" "),
            render: (m) => (
              <div className="catalog-name">
                <Link href={m.href}>{m.name}</Link>
                <small>{m.subtitle}</small>
                {m.offerings.some((o) => o.facts.retirement) && (
                  <small className="catalog-retiring">
                    {m.offerings.every((o) => o.facts.retirement)
                      ? "Scheduled for retirement"
                      : "Some listings retiring"}
                  </small>
                )}
              </div>
            ),
          },
          ...(!provider
            ? [
                {
                  label: "Provider",
                  value: (m: Row) =>
                    m.providers.map((id) => providerName(ctx, id)).join(", "),
                  render: (m: Row) => (
                    <div className="catalog-services">
                      {m.providers.map((id) => (
                        <Link href={page(ctx, "providers", id)} key={id}>
                          <ProviderIcon id={id} />
                          {providerName(ctx, id)}
                        </Link>
                      ))}
                    </div>
                  ),
                },
              ]
            : []),
          {
            label: "Task",
            value: (m) =>
              distinct(m.paths.map((p) => operations[p.operation])).join(", "),
          },
          {
            label: "Input and output",
            render: (m) => (
              <div className="catalog-io">
                {distinct(
                  m.paths.map((p) =>
                    [
                      media(p.inputs).map(format).join(", "),
                      media(p.outputs).map(format).join(", "),
                    ].join("|"),
                  ),
                ).map((pair) => {
                  const [inputs, outputs] = pair.split("|");
                  if (!inputs && !outputs)
                    return (
                      <span className="catalog-muted" key={pair}>
                        Not reported
                      </span>
                    );
                  return (
                    <span className="catalog-modes" key={pair}>
                      <span>{inputs || "—"}</span>
                      <ArrowRight aria-hidden />
                      <span>{outputs || "—"}</span>
                    </span>
                  );
                })}
              </div>
            ),
          },
          {
            label: "Context",
            value: (m) => m.context,
            render: (m) => (m.context ? number(m.context) : "—"),
          },
          {
            label: "API price (USD)",
            render: (m) =>
              m.local ? (
                <span className="catalog-muted">Self-hosted</span>
              ) : (
                <PricePair offers={m.offerings} />
              ),
          },
          {
            label: "Access",
            value: (m) => availability(ctx, m),
            render: (m) => (
              <>
                <OfferingState ctx={ctx} row={m} />
                {m.local && <small>Checked {shortDate(m.local.checked)}</small>}
              </>
            ),
          },
        ]}
      />
      <small className="catalog-note">
        {scope === "local" || (local.length > 0 && !all.length)
          ? "Each row shows a model from a provider account’s last successful check. Select a model to open it in its workspace."
          : "Context shows the largest matching window. Prices show standard USD rates. An asterisk marks variable pricing. Open a model for all rates and limits."}
      </small>
    </div>
  );
}
