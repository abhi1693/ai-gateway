"use client";

import {
  useAcceptInvitation,
  usePreviewInvitation,
  type AccountRef,
} from "@/lib/api/generated";
import { accountHref } from "@/lib/account-scope";
import { useEndSession } from "../session";
import { ApiError } from "@/lib/api/request";
import { replacePage } from "@/lib/navigation";
import type { AccountContext } from "@/features/workspace/context";
import { Button } from "@/ui/atoms";
import { Dialog } from "@/ui/organisms/dialog";
import { InvitationReview } from "./invitation-review";

export function InvitationDialog({
  ctx,
  id,
  close,
}: Readonly<{ ctx: AccountContext; id: string; close: () => void }>) {
  const logout = useEndSession(ctx.data.csrf_token);
  const preview = usePreviewInvitation(id, {
    query: { retry: false, gcTime: 0 },
  });
  const accept = useAcceptInvitation({ request: ctx.options });
  const invitation = preview.data;
  async function join() {
    let joined: AccountRef | undefined;
    const problem = await ctx.run(async () => {
      joined = await accept.mutateAsync({ data: { invitation_id: id } });
    }, "Organization joined.");
    if (!problem && joined) replacePage(accountHref(joined.id));
  }
  return (
    <Dialog
      className="workspace-form"
      title="Organization invitation"
      busy={ctx.busy || logout.busy}
      onDismiss={close}
    >
      <InvitationReview preview={preview} />
      {preview.error instanceof ApiError && preview.error.status === 404 && (
        <Button disabled={logout.busy} onClick={() => void logout.leave()}>
          Sign out
        </Button>
      )}
      {invitation && !preview.error && (
        <div className="actions">
          <Button disabled={ctx.busy} onClick={close}>
            Cancel
          </Button>
          <Button
            variant="primary"
            disabled={ctx.busy}
            onClick={() => void join()}
          >
            Join organization
          </Button>
        </div>
      )}
    </Dialog>
  );
}
