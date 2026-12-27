"use client";

import { useDialogPath } from "@/lib/dialog-path";
import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { getListInvitationsQueryKey } from "@/lib/api/generated";
import { invitationId } from "@/lib/account-scope";
import { InvitationDialog } from "./invitation-dialog";
import { Account } from "@/features/workspace/account";
import { canManage } from "@/features/workspace/context";
import { Button } from "@/ui/atoms";
import { InviteDialog } from "./dialogs";
import { Invitations, Members } from "./people";
import { roles } from "./roles";

export function MembersPage() {
  const client = useQueryClient();
  const { path, open, close: closePath } = useDialogPath("/members");
  const [invitation, setInvitation] = useState<string>();
  const close = () => {
    if (invitation) setInvitation(undefined);
    else closePath();
  };
  useEffect(() => {
    const id = invitationId();
    if (!id) return;
    setInvitation(id);
    const url = new URL(location.href);
    url.searchParams.delete("invitation");
    history.replaceState(null, "", url);
  }, []);
  return (
    <Account
      title="Members"
      action={({ account }) =>
        !account.own &&
        canManage(account.role) && (
          <Button variant="primary" onClick={() => open("/members/add")}>
            Invite people
          </Button>
        )
      }
    >
      {(ctx) => {
        const { account } = ctx.data;
        const role = roles[account.role];
        return (
          <div className="members">
            {account.own ? (
              <p>
                This organization is private. Only you can access its
                workspaces.
              </p>
            ) : (
              <p>
                Your role in <strong>{account.name}</strong>: {role.label}.{" "}
                {role.access}
              </p>
            )}
            <Members ctx={ctx} />
            {!account.own && canManage(account.role) && (
              <Invitations ctx={ctx} />
            )}
            {invitation && (
              <InvitationDialog id={invitation} ctx={ctx} close={close} />
            )}
            {!invitation &&
              path === "/members/add" &&
              !account.own &&
              canManage(account.role) && (
                <InviteDialog
                  ctx={ctx}
                  close={close}
                  refresh={() =>
                    client.invalidateQueries({
                      queryKey: getListInvitationsQueryKey(account.id),
                    })
                  }
                />
              )}
          </div>
        );
      }}
    </Account>
  );
}
