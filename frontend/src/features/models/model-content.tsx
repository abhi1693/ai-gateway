"use client";
import { Link } from "@/ui/atoms";
import { ErrorToast } from "@/ui/organisms/notifications";

import { ModelDetail } from "./model-detail";
import { ModelRuleForm } from "./model-rule-form";
import { WorkspaceModelTable } from "./workspace-model-table";
import { replacePage } from "@/lib/navigation";
import { modelKey as key } from "@/lib/model-link";
import {
  workspaceModels,
  href,
  type Model,
} from "@/features/models/workspace-models";
import { useState } from "react";
import { Confirm } from "@/ui/organisms/confirm";
import { Edit } from "@/features/resources/edit";
import { Missing } from "@/features/resources/missing";
import { recordId, type View } from "@/features/resources/records";
import { canManage, type Context } from "@/features/workspace/context";
import { useListModels, useDeleteModelRule } from "@/lib/api/generated";

export function ModelContent({
  ctx,
  view,
}: Readonly<{ ctx: Context; view: View }>) {
  const { data, run, busy, options } = ctx;
  const query = useListModels(undefined, {
    query: {
      refetchInterval: view === "list" || view === "detail" ? 300000 : false,
    },
  });
  const catalog = query.data ?? [];
  const remove = useDeleteModelRule({ request: options });
  const names = [
    ...Object.keys(data.providers),
    ...data.subscriptions,
    ...data.managed_accounts,
  ];
  const [filter, setFilter] = useState(() => {
    const p = new URLSearchParams(location.search).get("provider");
    return p && names.includes(p) ? p : "";
  });
  const [target, setTarget] = useState(filter || names[0] || "");
  const entries = workspaceModels(data, catalog, names);
  const row = entries.find((m) => key(m.provider, m.name) === recordId());
  let current;
  if (view === "list") current = filter;
  else if (view === "add") current = target;
  else current = row?.provider;
  const errors = catalog.filter(
    (c) => c.error && (!current || current === c.source.split("/")[1]),
  );
  const editable = canManage(data.role);
  if (!editable && (view === "add" || view === "edit"))
    return <Link href="/models?view=workspace">View models</Link>;
  function actions(m: Model, compact = false) {
    if (!editable) return null;
    return (
      <div className="actions">
        <Edit href={href(m)} name={m.name} compact={compact} />
        {m.explicit && (
          <Confirm
            compact={compact}
            title={"Delete the rule for " + m.name + "?"}
            label="Delete rule"
            busy={busy}
            action={() =>
              run(async () => {
                await remove.mutateAsync({
                  name: m.provider,
                  params: { model: m.name },
                });
                if (!compact) replacePage("/models?view=workspace");
              }, "Model access rule deleted. Default access restored.")
            }
          >
            This restores automatic access for {m.provider}. The model remains
            in the provider’s catalog.
          </Confirm>
        )}
      </div>
    );
  }
  function content() {
    if (view === "list")
      return (
        <WorkspaceModelTable
          data={data}
          entries={entries}
          names={names}
          filter={filter}
          setFilter={setFilter}
          loading={query.isLoading}
          refreshing={query.isFetching}
          refresh={() => void query.refetch()}
          actions={actions}
        />
      );
    if (query.isLoading)
      return <output className="status-block">Loading models…</output>;
    if (view !== "add" && !row)
      return <Missing href="/models?view=workspace" />;
    if (view === "detail" && row)
      return <ModelDetail ctx={ctx} row={row} actions={actions(row)} />;
    return (
      <ModelRuleForm
        ctx={ctx}
        row={row}
        names={names}
        entries={entries}
        target={target}
        setTarget={setTarget}
      />
    );
  }
  return (
    <>
      {query.isError && (
        <ErrorToast message="Catalog refresh failed. Saved rules are still available." />
      )}
      {errors.map((c) => (
        <p role="alert" key={c.source}>
          <strong>{c.source.split("/")[1]}</strong>
          {" · "}
          {c.checked && "Showing the last saved catalog. "}
          {c.error === "catalog unavailable"
            ? "Check this provider account’s credentials and endpoint."
            : c.error}
        </p>
      ))}
      {content()}
    </>
  );
}
