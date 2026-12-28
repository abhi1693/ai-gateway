"use client";

import { Account } from "@/features/workspace/account";
import { accountHref } from "@/lib/account-scope";
import { replacePage } from "@/lib/navigation";
import { CreateOrganizationDialog, JoinDialog } from "./members/dialogs";

export function OrganizationAction({
  action,
}: Readonly<{ action: "add" | "join" }>) {
  const Dialog = action === "add" ? CreateOrganizationDialog : JoinDialog;
  return (
    <Account
      standalone
      title="Workspaces"
      page={action === "add" ? "Create organization" : "Join an organization"}
    >
      {(ctx) => (
        <Dialog
          ctx={ctx}
          close={() => replacePage(accountHref(ctx.data.account.id))}
        />
      )}
    </Account>
  );
}
