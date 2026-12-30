"use client";
import { ErrorToast } from "@/ui/organisms/notifications";

import { Box } from "lucide-react";
import { useGetModelRegistry, type WorkspaceInfo } from "@/lib/api/generated";
import { Link } from "@/ui/atoms";
import { Table } from "@/ui/organisms/table";
import { DetailSection } from "@/ui/organisms/detail";
import { PricePair } from "@/features/registry/price-pair";
import { operations, page, distinct } from "@/features/registry/format";
import { paths } from "@/features/registry/filters";

export function PublishedModels({
  data,
  provider,
}: Readonly<{
  data: WorkspaceInfo;
  provider: string;
}>) {
  const query = useGetModelRegistry();
  const registry = query.data;
  const models =
    registry?.models.filter((model) =>
      model.offerings.some((o) => o.provider === provider),
    ) ?? [];
  const renderRegistry = () => {
    if (!registry)
      return query.isError ? (
        <ErrorToast message="Couldn’t load the provider catalog." />
      ) : (
        <output className="status-block">Loading catalog…</output>
      );
    return (
      <>
        <p className="detail-note">
          Published catalog. Connect an account to check your access.
        </p>
        <Table
          label="published models"
          compact
          rows={models}
          rowId={(m) => m.id}
          empty="No published models for this provider."
          columns={[
            {
              label: "Model",
              value: (m) => m.name,
              render: (m) => (
                <Link
                  href={page({ registry, workspace: data }, "models", m.id)}
                >
                  {m.name}
                </Link>
              ),
            },
            { label: "Model ID", value: (m) => m.canonical_id },
            {
              label: "Published price",
              render: (m) => (
                <PricePair
                  offers={m.offerings
                    .filter((o) => o.provider === provider)
                    .map((o) => ({ ...o, matches: paths(o), listed: [] }))}
                />
              ),
            },
            {
              label: "Tasks",
              value: (m) =>
                distinct(
                  m.offerings
                    .filter((o) => o.provider === provider)
                    .flatMap(paths)
                    .map((p) => operations[p.operation]),
                ).join(", "),
            },
          ]}
        />
      </>
    );
  };
  return (
    <DetailSection title="Supported models" icon={Box}>
      {renderRegistry()}
    </DetailSection>
  );
}
