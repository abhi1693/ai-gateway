"use client";

import { AccountActions } from "./account-actions";
import type { BrowserAccounts } from "@/lib/api/generated";
import { Button } from "@/ui/atoms";
import { Identity } from "./identity";
import { useBrowserActions } from "./browser-session";
import { Registration } from "./registration";

// With no active account, choosing a remaining sign-in is always explicit.
export function ChooseAccount({
  session,
}: Readonly<{ session: BrowserAccounts }>) {
  const actions = useBrowserActions(session);
  const event = new URLSearchParams(location.search).get("account");
  return (
    <>
      <h1>Choose an account</h1>
      {event === "registration-required" ? (
        <Registration actions={actions} />
      ) : (
        <p>
          {event === "cancelled"
            ? "Sign-in cancelled. Your accounts are unchanged."
            : "Continue with an account signed in on this browser."}
        </p>
      )}
      {session.accounts.map((a) => (
        <Button
          key={a.id}
          className="account-choice"
          disabled={actions.busy}
          onClick={() => void actions.select(a.id)}
        >
          <Identity account={a} />
        </Button>
      ))}
      <AccountActions actions={actions} />
      {actions.error && <p role="alert">{actions.error}</p>}
    </>
  );
}
