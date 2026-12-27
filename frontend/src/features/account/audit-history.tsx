"use client";

import { useState } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { Account } from "@/features/workspace/account";
import { canManage } from "@/features/workspace/context";
import {
  useListAuditEvents,
  type AccountInfo,
  type AuditEntry,
} from "@/lib/api/generated";
import { Button } from "@/ui/atoms";
import { date } from "@/ui/date";
import { IconButton } from "@/ui/molecules";
import { PagerLayout } from "@/ui/molecules/pager-layout";
import { Table } from "@/ui/organisms/table";

const actions: Record<AuditEntry["action"], string> = {
  personal_created: "Personal organization created",
  team_created: "Organization created",
  account_renamed: "Organization renamed",
  ownership_transferred: "Ownership transferred",
  invitation_created: "Invitation created",
  invitation_revoked: "Invitation revoked",
  member_joined: "Member joined",
  member_left: "Member left",
  member_role_changed: "Member role changed",
  member_removed: "Member removed",
  workspace_created: "Workspace created",
  workspace_updated: "Workspace updated",
  workspace_default: "Default workspace changed",
  workspace_deleted: "Workspace deleted",
  budget_created: "Budget created",
  budget_updated: "Budget updated",
  budget_deleted: "Budget deleted",
  token_created: "API token created",
  token_updated: "API token updated",
  token_revoked: "API token revoked",
  token_rotated: "API token rotated",
  token_paused: "API token paused",
  token_resumed: "API token resumed",
  provider_saved: "Provider account saved",
  provider_removed: "Provider account removed",
  cache_defaults_updated: "Cache defaults updated",
  cache_saved: "Cache saved",
  cache_removed: "Cache removed",
  charges_corrected: "Charges corrected",
  statement_added: "Statement added",
  statement_deleted: "Statement deleted",
  permissions_updated: "Provider permissions updated",
  alias_saved: "Alias saved",
  alias_deleted: "Alias deleted",
};

function details(event: AuditEntry) {
  const { action, label, target_id, before, after } = event;
  const namesRole =
    action.startsWith("member_") ||
    action.startsWith("invitation_") ||
    action === "ownership_transferred";
  const value = [before, after]
    .filter(Boolean)
    .map((v) => (namesRole && v ? v[0].toUpperCase() + v.slice(1) : v))
    .join(" → ");
  if (action === "account_renamed" || action === "workspace_default")
    return value;
  if (action === "workspace_updated" && before !== after) return value;
  const target = label || target_id.slice(0, 8);
  return (
    <div className="member-name">
      <span>{target}</span>
      {value && before !== after && <small>{value}</small>}
    </div>
  );
}

function Events({ data }: Readonly<{ data: AccountInfo }>) {
  const [cursors, setCursors] = useState<string[]>([]);
  const query = useListAuditEvents(data.account.id, { before: cursors.at(-1) });
  const next = query.data?.next;
  const pager = (
    <PagerLayout summary={`Page ${cursors.length + 1}`}>
      <IconButton
        label="Newer events"
        icon={ChevronLeft}
        disabled={!cursors.length}
        onClick={() => setCursors(cursors.slice(0, -1))}
      />
      <IconButton
        label="Older events"
        icon={ChevronRight}
        disabled={!next}
        onClick={() => {
          if (next) setCursors([...cursors, next]);
        }}
      />
    </PagerLayout>
  );
  return (
    <>
      <p>
        Changes to <strong>{data.account.name}</strong> and its workspaces,
        newest first.
      </p>
      {query.isPending && <output>Loading audit history…</output>}
      {query.error && (
        <p role="alert">
          Could not load audit history.{" "}
          <Button onClick={() => void query.refetch()}>Try again</Button>
        </p>
      )}
      {query.data && (
        <Table<AuditEntry>
          label="audit history"
          rows={query.data.items}
          rowId={(event) => event.id}
          pager={cursors.length || next ? pager : null}
          empty="No changes recorded yet."
          columns={[
            { label: "Event", value: (e) => actions[e.action] },
            { label: "Details", render: details },
            {
              label: "Changed by",
              value: (e) => e.actor || "Member " + e.actor_id.slice(0, 8),
            },
            {
              label: "Scope",
              value: (e) =>
                e.workspace_id
                  ? (data.workspaces.find((w) => w.id === e.workspace_id)
                      ?.name ?? "Deleted workspace")
                  : "Organization",
            },
            { label: "Time", value: (e) => date(e.created) },
          ]}
        />
      )}
    </>
  );
}

export function AuditHistory() {
  return (
    <Account title="Audit history">
      {({ data }) =>
        canManage(data.account.role) ? (
          <Events key={data.account.id} data={data} />
        ) : (
          <p>Only owners and admins can view audit history.</p>
        )
      }
    </Account>
  );
}
