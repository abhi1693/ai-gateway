"use client";

import { Account } from "@/features/workspace/account";
import { canManage } from "@/features/workspace/context";
import { useDialogPath } from "@/lib/dialog-path";
import { PageHeader } from "@/ui/organisms/page-header";
import { Button } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/copy-field";
import { RenameDialog } from "./members/dialogs";

export function OrganizationSettings() {
  const { path, open, close } = useDialogPath("/settings");
  return (
    <Account customHeader title="Settings" page="Organization settings">
      {(ctx) => {
        const { account } = ctx.data;
        if (!canManage(account.role))
          return (
            <p>Only owners and admins can manage organization settings.</p>
          );
        return (
          <>
            {" "}
            <PageHeader title="Organization settings" />{" "}
            <section className="organization-settings">
              <div className="organization-name">
                <div>
                  <h2>Organization name</h2>
                  {account.name}
                </div>
                <Button onClick={() => open("/edit")}>
                  Rename organization
                </Button>
              </div>
              <div>
                <h2>Organization ID</h2>
                <CopyField inline label="Organization ID" value={account.id} />
              </div>
              {path === "/edit" && <RenameDialog ctx={ctx} close={close} />}
            </section>
          </>
        );
      }}
    </Account>
  );
}
