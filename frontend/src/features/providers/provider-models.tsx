"use client";
import { canManage } from "@/features/workspace/context";
import { compareIdentifiers } from "@/lib/compare";
import { ErrorToast } from "@/ui/organisms/notifications";

import {
  modelLimit,
  contextColumn,
  rateColumn,
  accessColumn,
} from "@/features/models/model-columns";
import { Box } from "lucide-react";
import { useListModels, type WorkspaceInfo } from "@/lib/api/generated";
import { Link } from "@/ui/atoms";
import { Table, type Column } from "@/ui/organisms/table";
import { DetailSection } from "@/ui/organisms/detail";
import { CopyField } from "@/ui/molecules/fields";
import { href as accountHref, type Connection } from "./connections";
import {
  workspaceModels,
  href,
  type Model,
} from "@/features/models/workspace-models";

export function ProviderModels({
  accounts,
  data,
  individual = false,
}: Readonly<{
  accounts: Connection[];
  data: WorkspaceInfo;
  individual?: boolean;
}>) {
  const names = accounts.map((a) => a.name).sort(compareIdentifiers);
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
  if (models.some((m) => modelLimit(m) != null)) columns.push(contextColumn);
  columns.push(rateColumn("input"), rateColumn("output"), accessColumn);
  if (!individual && accounts[0]?.id !== "typesafe")
    columns.push({
      label: "Direct model ID",
      render: (m) => (
        <CopyField
          inline
          label={"model ID for " + m.name}
          value={m.provider + "/" + m.name}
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
  const renderModelLink = () => {
    if (individual)
      return (
        <Link href={"/models?provider=" + encodeURIComponent(names[0])}>
          View models
        </Link>
      );
    return models.length > 0 ? (
      <span>
        {models.length.toLocaleString()}{" "}
        {models.length === 1 ? "model" : "models"}
        {accounts.length > 1 ? " across accounts" : ""}
      </span>
    ) : null;
  };
  return (
    <DetailSection
      title="Supported models"
      icon={Box}
      action={renderModelLink()}
    >
      {query.isLoading && (
        <output className="status-block">Loading models…</output>
      )}
      {!query.isLoading && query.isError && (
        <ErrorToast
          message={
            (models.length ? "Showing the last model list. " : "") +
            "Couldn’t refresh models. Test the connection and try again."
          }
        />
      )}
      {!query.isLoading &&
        !query.isError &&
        accounts.map((a) => {
          const result = catalogs.find(
            (c) => c.source.split("/")[1] === a.name,
          );
          if (result && !result.error) return null;
          function failureMessage() {
            if (result?.error === "worker unavailable")
              return "Reconnect the account.";
            return result?.error && result.error !== "catalog unavailable"
              ? result.error
              : "Check the endpoint and credentials.";
          }
          return (
            <p role="alert" key={a.name}>
              Couldn’t load models for {a.name}. {failureMessage()}{" "}
              {canManage(data.role) && (
                <Link href={accountHref(a) + "/edit"}>Test connection</Link>
              )}
            </p>
          );
        })}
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
