"use client";

import { Dialog } from "@/ui/organisms/dialog";
import { useState } from "react";
import {
  useCreateWorkspace,
  useUpdateWorkspace,
  useDeleteWorkspace,
} from "@/lib/api/generated";
import { Form, Button, Input, Textarea } from "@/ui/atoms";
import { CopyField, Field } from "@/ui/molecules/fields";
import type { AccountContext } from "@/components/workspace/context";
import type { Editor } from "./editor";

export function WorkspaceDialog({
  ctx,
  editor,
  close,
}: {
  ctx: AccountContext;
  editor: Editor;
  close: () => void;
}) {
  const { action, item } = editor;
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
    else close();
  }
  return (
    <Dialog
      className="workspace-form"
      busy={ctx.busy}
      onDismiss={close}
      title={
        action === "create"
          ? "New workspace"
          : deleting
            ? "Delete workspace"
            : "Edit workspace"
      }
    >
      <Form
        onSubmit={() => {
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
          <Button type="button" disabled={ctx.busy} onClick={close}>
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
      </Form>
    </Dialog>
  );
}
