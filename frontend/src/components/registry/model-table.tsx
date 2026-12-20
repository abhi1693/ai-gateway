"use client";

import { useState } from "react";
import { SlidersHorizontal, ArrowRight } from "lucide-react";
import { Button, Badge, Link, Select, Label } from "@/ui/atoms";
import { Table } from "@/ui/organisms/table";
import { ProviderIcon } from "../connections";
import {
  blank,
  features,
  match,
  paths,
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
  textRate,
  usd,
  units,
  type CatalogContext,
  type Model,
} from "./format";

type Row = Omit<Model, "offerings"> & { offerings: MatchingOffer[] };
function service(ctx: CatalogContext, m: Row) {
  return distinct(m.offerings.map((o) => o.provider)).map((id) =>
    providerName(ctx, id),
  );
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
  const rows: Row[] = [];
  for (const model of ctx.registry.models) {
    const offers = model.offerings.flatMap((o) => match(ctx, o, filters));
    if (offers.length) rows.push({ ...model, offerings: offers });
  }
  const all = ctx.registry.models
    .flatMap((m) => m.offerings)
    .filter((o) => !provider || o.provider === provider);
  const choices = (key: "inputs" | "outputs") =>
    media(all.flatMap(paths).flatMap((p) => p[key])).sort();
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
                  .filter((p) => all.some((o) => o.provider === p.id))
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
                  all.some((o) => paths(o).some((p) => p.operation === op)),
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
              <option value="supported">Router supported</option>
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
                m.canonical_id,
                m.family,
                ...m.offerings.map((o) => o.upstream_id),
              ].join(" "),
            render: (m) => (
              <div className="catalog-name">
                <Link href={page(ctx, "models", m.id)}>{m.name}</Link>
                <small>{m.canonical_id}</small>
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
                  value: (m: Row) => service(ctx, m).join(", "),
                  render: (m: Row) => (
                    <div className="catalog-services">
                      {distinct(m.offerings.map((o) => o.provider)).map(
                        (id) => (
                          <Link href={page(ctx, "providers", id)} key={id}>
                            <ProviderIcon id={id} />
                            {providerName(ctx, id)}
                          </Link>
                        ),
                      )}
                    </div>
                  ),
                },
              ]
            : []),
          {
            label: "Task",
            value: (m) =>
              distinct(
                m.offerings.flatMap((o) =>
                  o.matches.map((p) => operations[p.operation]),
                ),
              ).join(", "),
          },
          {
            label: "Input and output",
            render: (m) => (
              <div className="catalog-io">
                {distinct(
                  m.offerings.flatMap((o) =>
                    o.matches.map((p) =>
                      [
                        media(p.inputs).map(format).join(", "),
                        media(p.outputs).map(format).join(", "),
                      ].join("|"),
                    ),
                  ),
                ).map((pair) => {
                  const [inputs, outputs] = pair.split("|");
                  return (
                    <span className="catalog-modes" key={pair}>
                      <span>{inputs}</span>
                      <ArrowRight aria-hidden />
                      <span>{outputs}</span>
                    </span>
                  );
                })}
              </div>
            ),
          },
          {
            label: "Context",
            value: (m) => cap(m.offerings),
            render: (m) => (cap(m.offerings) ? number(cap(m.offerings)) : "—"),
          },
          {
            label: "API price (USD)",
            render: (m) => <PricePair offers={m.offerings} />,
          },
          {
            label: ctx.workspace ? "Workspace" : "Router",
            value: (m) => availability(ctx, m),
            render: (m) => <OfferingState ctx={ctx} row={m} />,
          },
        ]}
      />
      <small className="catalog-note">
        Context shows the largest matching window. Prices show standard USD
        rates. An asterisk marks variable pricing. Open a model for all rates
        and limits.
      </small>
    </div>
  );
}
