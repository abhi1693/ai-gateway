"use client";

import { useEffect, useState } from "react";
import { Plus } from "lucide-react";
import { Button, Icon } from "@/ui/atoms";
import { Account } from "@/components/workspace/account";
import type { Editor } from "./editor";
import { WorkspaceDialog } from "./workspace-dialog";
import { WorkspaceDirectory } from "./workspace-directory";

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
          <WorkspaceDirectory ctx={ctx} edit={edit} />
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
