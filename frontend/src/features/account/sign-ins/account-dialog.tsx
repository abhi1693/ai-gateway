"use client";

import { confirmed } from "@/ui/feedback";
import { Dialog } from "@/ui/organisms/dialog";
import { useRef, useState, useEffect } from "react";
import { Check, LogOut, Pencil } from "lucide-react";
import type { AccountInfo } from "@/lib/api/generated";
import { SearchField } from "@/ui/molecules/fields";
import { Button, Icon } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";
import { name, useBrowserActions } from "./browser-session";
import { AccountActions } from "./account-actions";
import { AccountLabelForm } from "./account-label-form";
import { Identity } from "./identity";
import { Registration } from "./registration";

export function AccountDialog({
  session,
  close,
  registrationRequired,
}: Readonly<{
  session: AccountInfo;
  close: () => void;
  registrationRequired: boolean;
}>) {
  const [search, setSearch] = useState("");
  const [editing, setEditing] = useState("");
  const returnFocus = useRef("");
  const actions = useBrowserActions(session);
  const busy = actions.busy;
  const selected = session.accounts.find((a) => a.id === editing);
  // The rename dialog closes back to a still-modal account list.
  const [renamed, setRenamed] = useState("");
  useEffect(() => {
    if (renamed && !selected) {
      confirmed(renamed, "accounts");
      setRenamed("");
    }
  }, [renamed, selected]);
  if (selected) {
    function back() {
      actions.clearError();
      returnFocus.current = editing;
      setEditing("");
    }
    return (
      <Dialog
        className="account-dialog"
        title="Rename account"
        closeLabel="Cancel rename"
        busy={busy}
        onDismiss={back}
      >
        <AccountLabelForm
          account={selected}
          actions={actions}
          cancel={back}
          saved={(label) => {
            setRenamed(
              label.trim() ? "Account renamed." : "Account label removed.",
            );
            setSearch("");
            back();
          }}
        />
      </Dialog>
    );
  }
  const active = session.accounts.find((a) => a.id === session.active_account);
  const profiles = [
    ...(active ? [active] : []),
    ...session.accounts.filter((a) => a.id !== session.active_account),
  ];
  const query = search.trim().toLowerCase();
  const matches = profiles.filter((a) =>
    [name(a), a.email, a.name].some((field) =>
      field?.toLowerCase().includes(query),
    ),
  );
  return (
    <Dialog
      className="account-dialog"
      toasterId="accounts"
      title="Switch account"
      closeLabel="Close accounts"
      busy={busy}
      onDismiss={close}
    >
      <p>Switching accounts affects all AI Gateway tabs in this browser.</p>
      {registrationRequired && <Registration actions={actions} />}
      {profiles.length > 1 && (
        <SearchField
          label="Find account"
          value={search}
          disabled={busy}
          onChange={(e) => setSearch(e.target.value)}
        />
      )}
      {!matches.length && <small>No matching account</small>}
      <ul>
        {matches.map((a) => {
          const current = a.id === session.active_account;
          const title = name(a);
          return (
            <li key={a.id}>
              <div className="account-entry">
                {current ? (
                  <div className="account-choice" aria-current="true">
                    <Identity account={a} />
                    <span className="account-selected">
                      <Icon icon={Check} />
                      Current
                    </span>
                  </div>
                ) : (
                  <Button
                    className="account-choice"
                    variant="quiet"
                    aria-label={"Switch to " + title}
                    disabled={busy}
                    onClick={() => void actions.select(a.id)}
                  >
                    <Identity account={a} />
                  </Button>
                )}
                <IconButton
                  icon={Pencil}
                  label={"Rename " + title}
                  variant="quiet"
                  disabled={busy}
                  ref={(button) => {
                    if (button && !busy && returnFocus.current === a.id) {
                      returnFocus.current = "";
                      button.focus();
                    }
                  }}
                  onClick={() => {
                    actions.clearError();
                    setEditing(a.id);
                  }}
                />
                {profiles.length > 1 && (
                  <IconButton
                    icon={LogOut}
                    label={"Sign out of " + title}
                    variant="quiet"
                    disabled={busy}
                    onClick={() => void actions.remove(a.id)}
                  />
                )}
              </div>
            </li>
          );
        })}
      </ul>
      {actions.error && <p role="alert">{actions.error}</p>}
      <div className="account-actions">
        <AccountActions
          actions={actions}
          primary
          single={profiles.length <= 1}
        />
      </div>
    </Dialog>
  );
}
