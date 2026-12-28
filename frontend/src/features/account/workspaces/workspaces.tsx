"use client";

import { useState } from "react";
import { useDialogPath } from "@/lib/dialog-path";
import { Plus } from "lucide-react";
import { Button, Icon } from "@/ui/atoms";
import { Account } from "@/features/workspace/account";
import { canManage } from "@/features/workspace/context";
import type { Editor } from "./editor";
import { WorkspaceDialog } from "./workspace-dialog";
import { WorkspaceDirectory } from "./workspace-directory";

export function Workspaces() {
  const { path, open, close } = useDialogPath("/workspaces");
  const [deleting, setDeleting] = useState<Editor | null>(null);
  function edit(editor: Editor) {
    if (editor.action === "delete") setDeleting(editor);
    else
      open(
        editor.item
          ? "/workspaces/" + editor.item.id + "/edit"
          : "/workspaces/add",
      );
  }
  return (
    <Account
      title="Workspaces"
      description="Open a workspace to manage its provider accounts, aliases and API tokens."
      action={(data) =>
        canManage(data.account.role) && (
          <Button variant="primary" onClick={() => open("/workspaces/add")}>
            <Icon icon={Plus} />
            New workspace
          </Button>
        )
      }
    >
      {(ctx) => {
        const item = ctx.data.workspaces.find(
          (w) => path === "/workspaces/" + w.id + "/edit",
        );
        const editor: Editor | null =
          path === "/workspaces/add"
            ? { action: "create" }
            : item
              ? { action: "edit", item }
              : deleting;
        return (
          <>
            <WorkspaceDirectory ctx={ctx} edit={edit} />
            {editor && canManage(ctx.data.account.role) && (
              <WorkspaceDialog
                ctx={ctx}
                editor={editor}
                close={deleting ? () => setDeleting(null) : close}
              />
            )}
          </>
        );
      }}
    </Account>
  );
}
