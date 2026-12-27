import type { UseQueryResult } from "@tanstack/react-query";
import type { ErrorDetail, InvitationPreview } from "@/lib/api/generated";
import { ApiError } from "@/lib/api/request";
import { Button } from "@/ui/atoms";
import { date } from "@/ui/date";
import { roles } from "./roles";

export function InvitationReview({
  preview,
}: Readonly<{ preview: UseQueryResult<InvitationPreview, ErrorDetail> }>) {
  if (preview.isPending) return <output>Checking invitation…</output>;
  if (preview.error) {
    return preview.error instanceof ApiError && preview.error.status === 404 ? (
      <p role="alert">
        This invitation is unavailable. It may have expired, been used or been
        sent to a different verified email address.
      </p>
    ) : (
      <div role="alert">
        Could not load this invitation.{" "}
        <Button onClick={() => void preview.refetch()}>Try again</Button>
      </div>
    );
  }
  const invitation = preview.data;
  return (
    <>
      <p>
        Join <strong>{invitation.name}</strong> with the{" "}
        <strong>{roles[invitation.role].label}</strong> role.{" "}
        {roles[invitation.role].access}
      </p>
      <p>Joining won’t share any other workspaces.</p>
      <p>Expires {date(invitation.expires)}.</p>
    </>
  );
}
