"use client";

import { ArrowRightLeft, LogOut } from "lucide-react";
import {
  useListInvitations,
  useListMembers,
  useRemoveMember,
  useRevokeInvitation,
  useUpdateMember,
  useTransferOwnership,
  getListInvitationsQueryKey,
  type InvitationInfo,
  type Member,
} from "@/lib/api/generated";
import { accountHref } from "@/lib/account-scope";
import type { AccountContext } from "@/features/workspace/context";
import { useQueryClient } from "@tanstack/react-query";
import { Badge, Button } from "@/ui/atoms";
import { Select } from "@/ui/molecules/select";
import { Confirm } from "@/ui/organisms/confirm";
import { Table } from "@/ui/organisms/table";
import { grantable, memberName, roles, type Role } from "./roles";

const day = (seconds: number) =>
  new Date(seconds * 1000).toLocaleDateString(undefined, {
    dateStyle: "medium",
  });

export function Members({ ctx }: Readonly<{ ctx: AccountContext }>) {
  const { account } = ctx.data;
  const members = useListMembers(account.id);
  const client = useQueryClient();
  const transfer = useTransferOwnership({ request: ctx.options });
  const anotherOwner = members.data?.some(
    (m) => !m.is_self && m.role === "owner",
  );
  async function refresh() {
    await Promise.all([
      members.refetch(),
      client.invalidateQueries({
        queryKey: getListInvitationsQueryKey(account.id),
      }),
    ]);
  }
  const update = useUpdateMember({ request: ctx.options });
  const remove = useRemoveMember({ request: ctx.options });
  const allowed = grantable(account.role);
  const target = (member: Member) => ({
    accountId: account.id,
    memberId: member.id,
  });
  const editable = (member: Member) =>
    !member.is_self && !member.is_holder && allowed.includes(member.role);

  function leave(member: Member) {
    const remaining = ctx.data.accounts.find(
      (entry) => entry.id !== account.id,
    );
    return ctx.run(
      async () => {
        await remove.mutateAsync(target(member));
      },
      "You left the organization.",
      remaining ? accountHref(remaining.id) : "/onboarding",
    );
  }
  return (
    <section>
      <h2>People</h2>
      {members.error && (
        <p role="alert">
          Could not load members.{" "}
          <Button onClick={() => void members.refetch()}>Try again</Button>
        </p>
      )}
      {members.isPending && <p>Loading members…</p>}
      {members.data && (
        <Table<Member>
          label="members"
          rows={members.data}
          rowId={(m) => m.id}
          compact
          empty="No members."
          columns={[
            {
              label: "Name",
              value: memberName,
              render: (m) => (
                <div className="member-name">
                  <span>
                    {memberName(m)} {m.is_self && <Badge muted>You</Badge>}{" "}
                    {m.is_holder && <Badge muted>Personal</Badge>}
                  </span>
                  {m.email && m.name && <small>{m.email}</small>}
                </div>
              ),
            },
            {
              label: "Role",
              value: (m) => roles[m.role].label,
              render: (m) =>
                editable(m) ? (
                  <Select
                    aria-label={"Role for " + memberName(m)}
                    value={m.role}
                    disabled={ctx.busy}
                    onChange={(e) => {
                      const role = e.target.value as Role;
                      void ctx.run(async () => {
                        await update.mutateAsync({
                          ...target(m),
                          data: { role },
                        });
                        await refresh();
                      }, "Role updated.");
                    }}
                  >
                    {allowed.map((value) => (
                      <option key={value} value={value}>
                        {roles[value].label}
                      </option>
                    ))}
                  </Select>
                ) : (
                  roles[m.role].label
                ),
            },
            {
              label: "Joined",
              value: (m) => m.created,
              render: (m) => day(m.created),
            },
            {
              label: "Actions",
              rowAction: true,
              render: (m) => {
                if (
                  m.is_holder ||
                  (m.is_self && m.role === "owner" && !anotherOwner)
                )
                  return null;
                if (m.is_self)
                  return (
                    <Confirm
                      label="Leave"
                      title={"Leave " + account.name}
                      icon={<LogOut />}
                      compact
                      busy={ctx.busy}
                      action={() => leave(m)}
                    >
                      You lose access to its workspaces right away. You need a
                      new invitation to return.
                    </Confirm>
                  );
                if (!editable(m)) return null;
                return (
                  <div className="actions">
                    {account.role === "owner" && !account.own && (
                      <Confirm
                        label="Transfer ownership"
                        title={"Transfer ownership to " + memberName(m)}
                        icon={<ArrowRightLeft />}
                        compact
                        busy={ctx.busy}
                        action={() =>
                          ctx.run(async () => {
                            await transfer.mutateAsync({
                              accountId: account.id,
                              data: { member_id: m.id },
                            });
                            await refresh();
                          }, "Ownership transferred.")
                        }
                      >
                        {memberName(m)} will own {account.name}. You’ll become
                        an admin and your pending invitations will be withdrawn.
                        Other owners keep their roles.
                      </Confirm>
                    )}
                    <Confirm
                      label="Remove"
                      title={"Remove " + memberName(m)}
                      compact
                      busy={ctx.busy}
                      action={() =>
                        ctx.run(async () => {
                          await remove.mutateAsync(target(m));
                          await refresh();
                        }, "Member removed.")
                      }
                    >
                      They lose access right away. API tokens belong to the
                      workspace and keep working, so replace any this person
                      could have copied.
                    </Confirm>
                  </div>
                );
              },
            },
          ]}
        />
      )}
    </section>
  );
}

export function Invitations({ ctx }: Readonly<{ ctx: AccountContext }>) {
  const { account } = ctx.data;
  const invitations = useListInvitations(account.id);
  const revoke = useRevokeInvitation({ request: ctx.options });
  return (
    <section>
      <h2>Pending invitations</h2>
      {invitations.isPending && <p>Loading invitations…</p>}
      {invitations.error && (
        <p role="alert">
          Could not load invitations.{" "}
          <Button onClick={() => void invitations.refetch()}>Try again</Button>
        </p>
      )}
      {invitations.data && (
        <Table<InvitationInfo>
          label="invitations"
          rows={invitations.data}
          rowId={(i) => i.id}
          compact
          empty="No pending invitations."
          columns={[
            {
              label: "For",
              value: (i) => i.email ?? "",
              render: (i) => i.email ?? "Anyone with the code",
            },
            {
              label: "Role",
              value: (i) => roles[i.role].label,
              render: (i) => roles[i.role].label,
            },
            {
              label: "Expires",
              value: (i) => i.expires,
              render: (i) => day(i.expires),
            },
            {
              label: "Actions",
              rowAction: true,
              render: (i) =>
                grantable(account.role).includes(i.role) ? (
                  <Confirm
                    label="Revoke"
                    title={
                      "Revoke invitation for " +
                      (i.email ?? "anyone with the code")
                    }
                    compact
                    busy={ctx.busy}
                    action={() =>
                      ctx.run(async () => {
                        await revoke.mutateAsync({
                          accountId: account.id,
                          invitationId: i.id,
                        });
                        await invitations.refetch();
                      }, "Invitation revoked.")
                    }
                  >
                    The code stops working right away.
                  </Confirm>
                ) : null,
            },
          ]}
        />
      )}
    </section>
  );
}
