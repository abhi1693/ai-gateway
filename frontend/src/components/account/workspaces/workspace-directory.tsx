"use client";
import { notifyError } from "@/components/notifications";

import { useEffect, useMemo } from "react";
import { KeyRound, PanelsTopLeft, Pencil, Star, Trash2 } from "lucide-react";
import { useSetDefaultWorkspace } from "@/lib/api/generated";
import { workspaceHref } from "@/lib/navigation";
import { Badge, Icon, IconButton, Link } from "@/ui/atoms";
import { Table } from "@/ui/organisms/table";
import type { AccountContext } from "@/components/workspace/context";
import { useCosts, useControls } from "@/components/costs/shared";
import type { Editor, DirectoryRow } from "./editor";
import { WorkspaceCost } from "./workspace-cost";

export function WorkspaceDirectory({
  ctx,
  edit,
}: Readonly<{
  ctx: AccountContext;
  edit: (value: Editor | null) => void;
}>) {
  const choose = useSetDefaultWorkspace({ request: ctx.options });
  const limits = useControls(false);
  const activity = useCosts(false, { group: "workspace", period: "month" });
  const rows = useMemo(() => {
    const usage = new Map(
      activity.data?.groups.map((row) => [row.id, row.current]),
    );
    const balances = new Map(
      limits.data?.budgets
        .filter(
          (b) =>
            b.scope === "workspace" &&
            b.period === "month" &&
            (b.period_count ?? 1) === 1,
        )
        .map((b) => [b.subject, b.available]),
    );
    return ctx.data.workspaces.map((w) => ({
      ...w,
      usage: usage.get(w.id),
      remaining: balances.get(w.id),
    }));
  }, [ctx.data.workspaces, activity.data, limits.data]);
  useEffect(() => {
    const url = new URL(location.href);
    if (url.searchParams.get("oauth") !== "openrouter_failed") return;
    url.searchParams.delete("oauth");
    history.replaceState(null, "", url);
    notifyError(
      "OpenRouter authorization was cancelled or denied. Open the original workspace to try again.",
    );
  }, []);
  return (
    <>
      <Table<DirectoryRow>
        label="workspaces"
        rows={rows}
        rowId={(w) => w.id}
        compact
        empty="Create a workspace to get started."
        columns={[
          {
            label: "Name",
            value: (w) => w.name,
            render: (w) => (
              <div className="workspace-name">
                <Icon icon={PanelsTopLeft} />
                <Link href={workspaceHref(w.id)}>{w.name}</Link>
                {w.is_default && <Badge>Default</Badge>}
              </div>
            ),
          },
          {
            label: "Description",
            value: (w) => w.description,
            render: (w) => (
              <span className="workspace-description">
                {w.description || "—"}
              </span>
            ),
          },
          {
            label: "Spend · month",
            value: (w) => Number(w.usage?.known ?? -1),
            render: (w) =>
              activity.isPending ? (
                "…"
              ) : activity.error ? (
                "Unavailable"
              ) : (
                <WorkspaceCost row={w} />
              ),
          },
          {
            label: "API tokens",
            value: (w) => w.token_count,
            render: (w) => (
              <Link
                href={workspaceHref(w.id, "/tokens")}
                className="workspace-count"
                aria-label={w.name + " API tokens, " + w.token_count}
              >
                <Icon icon={KeyRound} />
                {w.token_count}
              </Link>
            ),
          },
          {
            label: "Actions",
            rowAction: true,
            render: (w) => (
              <div className="actions">
                {!w.is_default && (
                  <IconButton
                    icon={Star}
                    label={"Make " + w.name + " default"}
                    disabled={ctx.busy}
                    onClick={() =>
                      void ctx.run(
                        () =>
                          choose.mutateAsync({
                            workspaceId: w.id,
                            data: { version: w.version },
                          }),
                        "Default workspace updated.",
                      )
                    }
                  />
                )}
                <IconButton
                  icon={Pencil}
                  label={"Edit " + w.name}
                  disabled={ctx.busy}
                  onClick={() => edit({ action: "edit", item: w })}
                />
                <IconButton
                  icon={Trash2}
                  variant="danger"
                  label={"Delete " + w.name}
                  title={
                    w.is_default
                      ? "Choose another default workspace before deleting this one."
                      : "Delete " + w.name
                  }
                  disabled={ctx.busy || w.is_default}
                  onClick={() => edit({ action: "delete", item: w })}
                />
              </div>
            ),
          },
        ]}
      />
    </>
  );
}
