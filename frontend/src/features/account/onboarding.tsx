"use client";

import { useEffect, useState } from "react";
import {
  useAcceptInvitation,
  useCreateOrganization,
  useGetOnboarding,
  usePreviewInvitation,
  type OnboardingSession,
} from "@/lib/api/generated";
import { accountHref, invitationId, withInvitation } from "@/lib/account-scope";
import { ApiError } from "@/lib/api/request";
import { replacePage, workspaceHref } from "@/lib/navigation";
import { Button, Form, Input } from "@/ui/atoms";
import { setupPath } from "../workspace/setup-path";
import { SetupFrame } from "../workspace/setup-frame";
import { Field } from "@/ui/molecules/fields";
import { InvitationReview } from "./members/invitation-review";
import { useEndSession, useSessionChanges } from "./session";

export function Onboarding() {
  useSessionChanges();
  return <Session />;
}

function Session() {
  const { data, error, refetch } = useGetOnboarding();
  useEffect(() => {
    if (!(error instanceof ApiError)) return;
    if (error.status === 401) replacePage(withInvitation("/"));
    if (error.status === 409) {
      replacePage(withInvitation("/"));
    }
  }, [error]);
  if (data) return <OrganizationForm session={data} />;
  return (
    <SetupFrame>
      {error ? (
        <div className="onboarding-panel">
          <p role="alert">We couldn’t load your sign-in details.</p>
          <Button onClick={() => void refetch()}>Try again</Button>
        </div>
      ) : (
        <output>Loading your account…</output>
      )}
    </SetupFrame>
  );
}

function problemMessage(error: unknown, joining: boolean) {
  if (error instanceof ApiError) {
    if (error.status === 403)
      return joining
        ? "Check that you’re signed in with the invited email address."
        : "Your sign-in changed. Reload this page and try again.";
    if (error.status === 404)
      return "This invitation is invalid, expired or already used.";
    if (error.status === 422)
      return joining
        ? "Check the invitation code and try again."
        : "Check the organization name and remove any control characters.";
    if (error.status === 429)
      return "Too many attempts. Wait a moment and try again.";
  }
  return "We couldn’t save your changes. Please try again.";
}

function OrganizationForm({
  session,
}: Readonly<{ session: OnboardingSession }>) {
  const [invitation, setInvitation] = useState(invitationId);
  const [useCode, setUseCode] = useState(false);
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const logout = useEndSession(session.csrf_token);
  const request = { headers: { "X-CSRF-Token": session.csrf_token } };
  const create = useCreateOrganization({
    request,
    mutation: {
      onSuccess(created) {
        replacePage(
          workspaceHref(created.workspace_id, setupPath, created.account_id),
        );
      },
    },
  });
  const accept = useAcceptInvitation({
    request,
    mutation: {
      onSuccess(joined) {
        replacePage(accountHref(joined.id));
      },
    },
  });
  const preview = usePreviewInvitation(invitation ?? "", {
    query: { enabled: !!invitation },
  });
  const joining = !!invitation || useCode;
  const { isPending, isSuccess, error } = joining ? accept : create;
  const saving = isPending || isSuccess;
  const busy = saving || logout.busy;
  const expired =
    !!invitation && error instanceof ApiError && error.status === 404;
  const canSubmit = !invitation || (preview.isSuccess && !expired);
  const valid = joining ? !!(invitation || code.trim()) : !!name.trim();
  const identity = session.email || session.name;

  useEffect(() => {
    // A second tab may have completed setup while this form was open.
    if (error instanceof ApiError && error.status === 409) replacePage("/");
  }, [error]);

  function submit() {
    if (busy || !valid || !canSubmit) return;
    if (invitation) accept.mutate({ data: { invitation_id: invitation } });
    else if (useCode) accept.mutate({ data: { token: code.trim() } });
    else create.mutate({ data: { name: name.trim() } });
  }

  function switchForm() {
    if (invitation) {
      history.replaceState(null, "", "/onboarding");
      setInvitation(undefined);
    }
    setUseCode(!joining);
    setCode("");
    accept.reset();
    create.reset();
  }

  const action = joining ? "Join organization" : "Create organization";
  const pending = joining ? "Joining…" : "Creating…";
  return (
    <SetupFrame step={joining ? undefined : "organization"}>
      <Form
        className="onboarding-panel"
        aria-labelledby="onboarding-title"
        onSubmit={submit}
      >
        <h1 id="onboarding-title">
          {joining ? "Join an organization" : "Create your organization"}
        </h1>
        {invitation && !expired && <InvitationReview preview={preview} />}
        {useCode && (
          <Field
            label="Invitation code"
            hint="Enter the single-use code you received from an owner or admin."
          >
            {(props) => (
              <Input
                {...props}
                autoFocus
                required
                autoComplete="off"
                spellCheck={false}
                maxLength={128}
                disabled={busy}
                value={code}
                onChange={(e) => setCode(e.target.value)}
              />
            )}
          </Field>
        )}
        {!joining && (
          <Field label="Organization name">
            {(props) => (
              <Input
                {...props}
                required
                autoFocus
                maxLength={80}
                autoComplete="organization"
                placeholder="Acme Studio"
                disabled={busy}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            )}
          </Field>
        )}
        {error && <p role="alert">{problemMessage(error, joining)}</p>}
        <div className="onboarding-actions">
          {canSubmit && (
            <Button
              type="submit"
              variant="primary"
              disabled={busy || !valid}
              aria-busy={saving}
            >
              {saving ? pending : action}
            </Button>
          )}
          <Button disabled={busy} onClick={switchForm}>
            {joining ? "Create an organization" : "Join with a code"}
          </Button>
        </div>
        <div className="onboarding-identity">
          {identity && <span>{identity}</span>}
          <Button
            variant="quiet"
            disabled={busy}
            onClick={() => void logout.leave()}
          >
            Sign out
          </Button>
        </div>
      </Form>
    </SetupFrame>
  );
}
