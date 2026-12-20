"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  KeyRound,
  PanelsTopLeft,
  Pencil,
  Plus,
  Star,
  Trash2,
  X,
} from "lucide-react";
import {
  useCreateWorkspace,
  useUpdateWorkspace,
  useDeleteWorkspace,
  useSetDefaultWorkspace,
  type WorkspaceSummary,
  type Spend,
} from "@/lib/api/generated";
import { workspaceHref } from "@/lib/navigation";
import {
  Badge,
  Button,
  Icon,
  IconButton,
  Input,
  Link,
  Textarea,
} from "@/ui/atoms";
import { CopyField, Field } from "@/ui/molecules/fields";
import { Table } from "@/ui/organisms/table";
import { Account, type AccountContext } from "../workspace";
import {
  useCosts,
  useControls,
  hasSpend,
  usd,
  costLink,
} from "../costs/shared";

type Editor =
  | { action: "create"; item?: undefined }
  | { action: "edit" | "delete"; item: WorkspaceSummary };

function WorkspaceDialog({
  ctx,
  editor,
  close,
}: {
  ctx: AccountContext;
  editor: Editor;
  close: () => void;
}) {
  const { action, item } = editor;
  const dialog = useRef<HTMLDialogElement>(null);
  const [name, setName] = useState(action === "edit" ? item.name : "");
  const [description, setDescription] = useState(item?.description ?? "");
  const [error, setError] = useState("");
  const options = { request: ctx.options };
  const create = useCreateWorkspace(options);
  const update = useUpdateWorkspace(options);
  const remove = useDeleteWorkspace(options);
  const deleting = action === "delete";
  const label = deleting
    ? "Delete workspace"
    : action === "edit"
      ? "Save changes"
      : "Create workspace";
  const valid = deleting ? name === item.name : !!name.trim();
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  function dismiss() {
    dialog.current?.close();
    close();
  }
  async function submit() {
    if (ctx.busy || !valid) return;
    setError("");
    const data = { name, description };
    const result = await ctx.run(async () => {
      if (action === "create") await create.mutateAsync({ data });
      else if (action === "edit")
        await update.mutateAsync({
          workspaceId: item.id,
          data: { ...data, version: item.version },
        });
      else
        await remove.mutateAsync({
          workspaceId: item.id,
          data: { name, version: item.version },
        });
    }, "");
    if (result) setError(result);
    else dismiss();
  }
  return (
    <dialog
      ref={dialog}
      className="workspace-form"
      aria-labelledby="workspace-dialog-title"
      onCancel={(e) => {
        e.preventDefault();
        if (!ctx.busy) dismiss();
      }}
    >
      <div className="dialog-heading">
        <h2 id="workspace-dialog-title">
          {action === "create"
            ? "New workspace"
            : deleting
              ? "Delete workspace"
              : "Edit workspace"}
        </h2>
        <IconButton
          label="Close"
          icon={X}
          disabled={ctx.busy}
          onClick={dismiss}
        />
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        {deleting ? (
          <>
            <p>
              This permanently deletes <strong>{item.name}</strong>, revokes its
              API tokens and removes its provider credentials, aliases, jobs,
              Playground chats, attached files and logs. This cannot be undone.
            </p>
            <Field
              label="Workspace name"
              hint={
                <>
                  Type <strong>{item.name}</strong> to confirm.
                </>
              }
            >
              {(props) => (
                <Input
                  {...props}
                  value={name}
                  required
                  autoComplete="off"
                  onChange={(e) => setName(e.target.value)}
                />
              )}
            </Field>
          </>
        ) : (
          <>
            <Field label="Name">
              {(props) => (
                <Input
                  {...props}
                  required
                  placeholder="e.g. Product research"
                  maxLength={80}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              )}
            </Field>
            <Field label="Description">
              {(props) => (
                <Textarea
                  {...props}
                  rows={3}
                  placeholder="Optional"
                  maxLength={500}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                />
              )}
            </Field>
            {item ? (
              <CopyField label="Workspace ID" value={item.id} />
            ) : (
              <small>
                New workspaces start empty. Provider accounts, API tokens,
                aliases and history stay separate.
              </small>
            )}
          </>
        )}
        {error && <div role="alert">{error}</div>}
        <div className="actions">
          <Button type="button" disabled={ctx.busy} onClick={dismiss}>
            Cancel
          </Button>
          <Button
            variant={deleting ? "destructive" : "primary"}
            type="submit"
            disabled={!valid || ctx.busy}
            aria-busy={ctx.busy}
          >
            {ctx.busy ? "Saving…" : label}
          </Button>
        </div>
      </form>
    </dialog>
  );
}

type DirectoryRow = WorkspaceSummary & { usage?: Spend; remaining?: string };
function WorkspaceCost({ row }: { row: DirectoryRow }) {
  const usage = row.usage;
  return (
    <>
      {usage && hasSpend(usage) ? (
        <Link
          href={workspaceHref(row.id, costLink({}, "summary", true))}
          aria-label={row.name + " costs this month"}
        >
          {usd(usage.known)}
        </Link>
      ) : usage?.calls ? (
        "—"
      ) : (
        "No calls"
      )}
      {!!Number(usage?.reserved) && (
        <small>{usd(usage?.reserved)} reserved</small>
      )}
      {row.remaining && <small>{usd(row.remaining)} remaining</small>}
    </>
  );
}

function Directory({
  ctx,
  edit,
}: {
  ctx: AccountContext;
  edit: (value: Editor | null) => void;
}) {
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
  const failed =
    new URLSearchParams(location.search).get("oauth") === "openrouter_failed";
  return (
    <>
      {failed && (
        <p role="alert">
          OpenRouter authorization was cancelled or denied. Open the original
          workspace to try again.
        </p>
      )}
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
                        "",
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

export function Workspaces() {
  const [editor, edit] = useState<Editor | null>(null);
  useEffect(() => {
    if (new URLSearchParams(location.search).get("new") === "1") {
      edit({ action: "create" });
      history.replaceState(null, "", "/account/workspaces");
    }
  }, []);
  return (
    <Account
      title="Workspaces"
      description="Open a workspace to manage its provider accounts, aliases and API tokens."
      action={
        <Button variant="primary" onClick={() => edit({ action: "create" })}>
          <Icon icon={Plus} />
          New workspace
        </Button>
      }
    >
      {(ctx) => (
        <>
          <Directory ctx={ctx} edit={edit} />
          {editor && (
            <WorkspaceDialog
              ctx={ctx}
              editor={editor}
              close={() => edit(null)}
            />
          )}
        </>
      )}
    </Account>
  );
}
