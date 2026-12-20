"use client";
import { Box } from "lucide-react";
import {
  useGetModelRegistry,
  useListModels,
  type WorkspaceInfo,
} from "@/lib/api/generated";
import { Badge, Link } from "@/ui/atoms";
import { Table, type Column } from "@/ui/organisms/table";
import { DetailSection } from "@/ui/templates/detail";
import { CopyField } from "@/ui/molecules/fields";
import { href as accountHref, type Connection } from "./connections";
import { workspaceModels, href, type Model } from "./workspace-models";
import { display } from "./model-insights";
import { operations, page, distinct } from "./registry/format";
import { paths } from "./registry/filters";

export function PublishedModels({
  data,
  provider,
}: {
  data: WorkspaceInfo;
  provider: string;
}) {
  const query = useGetModelRegistry();
  const registry = query.data;
  const models =
    registry?.models.filter((model) =>
      model.offerings.some((o) => o.provider === provider),
    ) ?? [];
  return (
    <DetailSection title="Supported models" icon={Box}>
      {!registry ? (
        query.isError ? (
          <p role="alert">Couldn’t load the provider catalog.</p>
        ) : (
          <p role="status">Loading catalog…</p>
        )
      ) : (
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
      )}
    </DetailSection>
  );
}

export function ProviderModels({
  accounts,
  data,
  individual = false,
}: {
  accounts: Connection[];
  data: WorkspaceInfo;
  individual?: boolean;
}) {
  const names = accounts.map((a) => a.name).sort();
  const query = useListModels(
    { account: names },
    {
      query: {
        enabled: !!names.length,
        refetchInterval: 300_000,
        retry: false,
      },
    },
  );
  const catalogs = query.data ?? [];
  const models = workspaceModels(data, catalogs, names).filter(
    (m) => m.visible,
  );
  const limits = (m: Model) => m.info?.values.context ?? m.info?.values.input;
  const columns: Column<Model>[] = [
    {
      label: "Model",
      value: (m) => m.name,
      render: (m) => (
        <>
          <Link href={href(m)}>{m.name}</Link>
          {!!m.defaults.length && <small>Account default</small>}
        </>
      ),
    },
  ];
  if (accounts.length > 1)
    columns.push({ label: "Account", value: (m) => m.provider });
  if (models.some((m) => limits(m) != null))
    columns.push({
      label: "Context / input",
      value: (m) => Number(limits(m) ?? -1),
      render: (m) => display(limits(m)),
    });
  columns.push({
    label: "Access",
    value: (m) => (m.enabled ? "Enabled" : "Disabled"),
    render: (m) => (
      <Badge muted={!m.enabled}>{m.enabled ? "Enabled" : "Disabled"}</Badge>
    ),
  });
  if (!individual && accounts[0]?.id !== "typesafe")
    columns.push({
      label: "Direct model ID",
      render: (m) => (
        <CopyField
          inline
          label={"model ID for " + m.name}
          value={"provider/" + m.provider + "/" + m.name}
        />
      ),
    });
  const empty = accounts.filter((a) =>
    catalogs.some(
      (c) =>
        c.source.split("/")[1] === a.name &&
        !c.error &&
        !Object.values(c.models ?? {}).some((s) => s !== "hidden"),
    ),
  );
  return (
    <DetailSection
      title="Supported models"
      icon={Box}
      action={
        individual ? (
          <Link href={"/models?provider=" + encodeURIComponent(names[0])}>
            View models
          </Link>
        ) : models.length > 0 ? (
          <span>
            {models.length.toLocaleString()}{" "}
            {models.length === 1 ? "model" : "models"}
            {accounts.length > 1 ? " across accounts" : ""}
          </span>
        ) : null
      }
    >
      {query.isLoading ? (
        <p role="status">Loading models…</p>
      ) : query.isError ? (
        <p role="alert">
          {models.length ? "Showing the last model list. " : ""}Couldn’t refresh
          models. Test the connection and try again.
        </p>
      ) : (
        accounts.map((a) => {
          const result = catalogs.find(
            (c) => c.source.split("/")[1] === a.name,
          );
          if (result && !result.error) return null;
          return (
            <p role="alert" key={a.name}>
              Couldn’t load models for {a.name}.{" "}
              {result?.error === "worker unavailable"
                ? "Reconnect the account."
                : result?.error && result.error !== "catalog unavailable"
                  ? result.error
                  : "Check the endpoint and credentials."}{" "}
              <Link href={accountHref(a) + "/edit"}>Test connection</Link>
            </p>
          );
        })
      )}
      {empty.length > 0 && (
        <p className="detail-note">
          No models reported by {empty.map((a) => a.name).join(", ")}.
          {accounts[0]?.id === "ollama"
            ? " Install a model on the Ollama server first."
            : ""}
        </p>
      )}
      {models.length > 0 && (
        <Table
          label="supported models"
          compact
          rows={models}
          rowId={href}
          columns={columns}
          empty="No matching models."
        />
      )}
    </DetailSection>
  );
}
