"use client";

import { Table } from "@/ui/organisms/table";
import {
  access,
  number,
  operations,
  providerName,
  shortDate,
  type CatalogContext,
  type Offer,
} from "./format";

export function ActivityTable({
  ctx,
  offers,
}: Readonly<{
  ctx: CatalogContext;
  offers: Offer[];
}>) {
  const { inventory } = ctx;
  if (!inventory) return null;
  const rows = offers.flatMap((offer) =>
    (inventory.activity[offer.id] ?? []).map((value) => ({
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
