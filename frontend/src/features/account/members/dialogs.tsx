"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import {
  useAcceptInvitation,
  useCreateInvitation,
  useCreateTeam,
  useRenameAccount,
  type InvitationSecret,
  type AccountRef,
} from "@/lib/api/generated";
import { visit } from "@/lib/navigation";
import { accountHref } from "@/lib/account-scope";
import type { AccountContext } from "@/features/workspace/context";
import { Button, Form, Input } from "@/ui/atoms";
import { CopyField, Field } from "@/ui/molecules/fields";
import { Select } from "@/ui/molecules/select";
import { Dialog } from "@/ui/organisms/dialog";
import { grantable, roles, type Role } from "./roles";

type Props = Readonly<{ ctx: AccountContext; close: () => void }>;

function EditorDialog({
  ctx,
  close,
  title,
  label,
  valid,
  submit,
  children,
}: Props &
  Readonly<{
    title: string;
    label: string;
    valid: boolean;
    submit: () => Promise<void>;
    children: ReactNode;
  }>) {
  return (
    <Dialog
      className="workspace-form"
      title={title}
      busy={ctx.busy}
      onDismiss={close}
    >
      <Form
        onSubmit={() => {
          if (valid && !ctx.busy) void submit();
        }}
      >
        {children}
        <div className="actions">
          <Button disabled={ctx.busy} onClick={close}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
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

export function CreateOrganizationDialog({ ctx, close }: Props) {
  const [name, setName] = useState("");
  const input = useRef<HTMLInputElement>(null);
  useLayoutEffect(() => input.current?.focus(), []);
  const create = useCreateTeam({ request: ctx.options });
  async function submit() {
    let team: AccountRef | undefined;
    const problem = await ctx.run(async () => {
      team = await create.mutateAsync({ data: { name: name.trim() } });
    }, "Organization created.");
    if (!problem && team) visit(accountHref(team.id, "/members"));
  }
  return (
    <EditorDialog
      ctx={ctx}
      close={close}
      title="Create organization"
      label="Create organization"
      valid={!!name.trim()}
      submit={submit}
    >
      <p>
        Your new organization starts with one empty workspace. Your existing
        workspaces stay where they are.
      </p>
      <Field label="Organization name">
        {(props) => (
          <Input
            {...props}
            ref={input}
            required
            maxLength={80}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        )}
      </Field>
    </EditorDialog>
  );
}

export function RenameDialog({ ctx, close }: Props) {
  const { account } = ctx.data;
  const [name, setName] = useState(account.name);
  const rename = useRenameAccount({ request: ctx.options });
  async function submit() {
    const problem = await ctx.run(
      () => rename.mutateAsync({ accountId: account.id, data: { name } }),
      "Organization renamed.",
    );
    if (!problem) close();
  }
  return (
    <EditorDialog
      ctx={ctx}
      close={close}
      title="Rename organization"
      label="Save changes"
      valid={!!name.trim()}
      submit={submit}
    >
      <Field
        label="Organization name"
        hint={
          account.own
            ? "Only you see this name."
            : "Everyone in this organization sees this name."
        }
      >
        {(props) => (
          <Input
            {...props}
            required
            autoFocus
            maxLength={80}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        )}
      </Field>
    </EditorDialog>
  );
}

export function JoinDialog({ ctx, close }: Props) {
  const [token, setToken] = useState("");
  const accept = useAcceptInvitation({
    request: ctx.options,
    mutation: { gcTime: 0 },
  });
  async function submit() {
    let joined: AccountRef | undefined;
    const problem = await ctx.run(async () => {
      joined = await accept.mutateAsync({ data: { token: token.trim() } });
    }, "Organization joined.");
    if (!problem && joined) visit(accountHref(joined.id));
  }
  return (
    <EditorDialog
      ctx={ctx}
      close={close}
      title="Join an organization"
      label="Join organization"
      valid={!!token.trim()}
      submit={submit}
    >
      <Field
        label="Invitation code"
        hint="Paste the code an owner or admin gave you. It works once."
      >
        {(props) => (
          <Input
            {...props}
            required
            autoFocus
            autoComplete="off"
            spellCheck={false}
            maxLength={128}
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
        )}
      </Field>
    </EditorDialog>
  );
}

export function InviteDialog({
  ctx,
  close,
  refresh,
}: Props & Readonly<{ refresh: () => Promise<unknown> }>) {
  const { account } = ctx.data;
  const [role, setRole] = useState<Role>("member");
  const [email, setEmail] = useState("");
  const [secret, setSecret] = useState<InvitationSecret>();
  const invite = useCreateInvitation({
    request: ctx.options,
    mutation: { gcTime: 0 },
  });
  async function submit() {
    await ctx.run(async () => {
      setSecret(
        await invite.mutateAsync({
          accountId: account.id,
          data: { role, email: email.trim() || null },
        }),
      );
      invite.reset();
      await refresh();
    }, "Invitation created.");
  }
  if (secret)
    return (
      <Dialog
        className="workspace-form"
        title="Share this invitation"
        onDismiss={close}
      >
        {secret.email ? (
          <p>
            Send this link to <strong>{secret.email}</strong>. They must sign in
            with that verified address. It works once and expires in seven days.
          </p>
        ) : (
          <p>
            Send this code privately. The recipient signs in, opens{" "}
            <strong>Members</strong>, chooses <strong>Join with a code</strong>{" "}
            and pastes it. It works once, expires in seven days and won’t be
            shown again.
          </p>
        )}
        <CopyField
          label={secret.email ? "Invitation link" : "Invitation code"}
          value={
            secret.email
              ? location.origin + "/?invitation=" + secret.id
              : secret.token
          }
          autoFocus
        >
          <Button variant="primary" onClick={close}>
            Done
          </Button>
        </CopyField>
      </Dialog>
    );
  return (
    <EditorDialog
      ctx={ctx}
      close={close}
      title={"Invite to " + account.name}
      label="Create invitation"
      valid
      submit={submit}
    >
      <p>
        Access covers all current and future workspaces in this organization.
      </p>
      <Field label="Role" hint={roles[role].access}>
        {(props) => (
          <Select
            {...props}
            value={role}
            onChange={(e) => setRole(e.target.value as Role)}
          >
            {grantable(account.role).map((value) => (
              <option key={value} value={value}>
                {roles[value].label}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field
        label="Email (optional)"
        hint="Enter an address for a verified invitation link, or leave blank for a one-time code. No email is sent."
      >
        {(props) => (
          <Input
            {...props}
            type="email"
            maxLength={254}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        )}
      </Field>
    </EditorDialog>
  );
}
