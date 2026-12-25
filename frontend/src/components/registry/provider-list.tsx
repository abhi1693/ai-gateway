"use client";

import { Disclosure } from "@/ui/molecules/disclosure";
import { useState } from "react";
import { Link } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Table } from "@/ui/organisms/table";
import { ProviderIcon } from "@/components/providers/provider-icon";
import { groupHref, providerGroups } from "@/components/providers/directory";
import { distinct, operations, page, type CatalogContext } from "./format";
import { paths } from "./filters";
import { kinds, methods, offersFor } from "./catalog";

export function ProviderList({ ctx }: Readonly<{ ctx: CatalogContext }>) {
  const [kind, setKind] = useState("");
  const groups = ctx.workspace ? providerGroups(ctx.workspace) : [];
  const rows = ctx.registry.providers
    .filter((p) => !kind || kind === p.kind)
    .map((p) => {
      const offerings = offersFor(ctx, p.id);
      const local = ctx.localModels?.filter((m) => m.provider === p.id) ?? [];
      const models = ctx.registry.models.filter((m) =>
        m.offerings.some((o) => o.provider === p.id),
      );
      const group = groups.find((g) => g.id === p.id);
      return {
        ...p,
        models: models.length + local.length,
        tasks: distinct([
          ...offerings.flatMap(paths).map((p) => operations[p.operation]),
          ...(local.length ? [operations.chat] : []),
        ]),
        group,
      };
    });
  return (
    <div className="catalog-providers">
      <Table
        label="providers"
        rows={rows}
        rowId={(p) => p.id}
        empty="No matching providers."
        tools={
          <Select
            value={kind}
            aria-label="Provider type"
            onChange={(e) => setKind(e.target.value)}
          >
            <option value="">All provider types</option>
            {Object.entries(kinds).map(([k, label]) => (
              <option key={k} value={k}>
                {label}
              </option>
            ))}
          </Select>
        }
        columns={[
          {
            label: "Provider",
            value: (p) => p.name,
            render: (p) => (
              <Link
                className="catalog-brand"
                href={page(ctx, "providers", p.id)}
              >
                <ProviderIcon id={p.id} />
                {p.name}
              </Link>
            ),
          },
          { label: "Type", value: (p) => kinds[p.kind] },
          { label: "Sign-in", value: methods },
          {
            label: "Tasks",
            value: (p) => p.tasks.join(", "),
            render: (p) =>
              p.tasks.length > 2 ? (
                <Disclosure
                  className="catalog-tasks"
                  summary={
                    <>
                      {p.tasks.slice(0, 2).join(", ")}{" "}
                      <span>+{p.tasks.length - 2}</span>
                    </>
                  }
                >
                  {p.tasks.slice(2).join(", ")}
                </Disclosure>
              ) : (
                <span className="catalog-tasks">
                  {p.tasks.join(", ") || "Depends on your endpoint"}
                </span>
              ),
          },
          {
            label: "Models",
            value: (p) => p.models,
            render: (p) => (
              <Link href={page(ctx, "providers", p.id)}>
                {p.kind === "local" && !p.models ? "Local catalog" : p.models}
              </Link>
            ),
          },
          ...(ctx.workspace
            ? [
                {
                  label: "Workspace",
                  value: (p: (typeof rows)[number]) =>
                    p.group?.accounts.length ?? 0,
                  render: (p: (typeof rows)[number]) =>
                    p.group ? (
                      <Link href={groupHref(p.id)}>
                        {p.group.accounts.length
                          ? p.group.accounts.length + " connected"
                          : "Add account"}
                      </Link>
                    ) : (
                      "—"
                    ),
                },
              ]
            : []),
        ]}
      />
    </div>
  );
}
