"use client";
import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  Check,
  ChevronsUpDown,
  LogOut,
  Pencil,
  UserPlus,
  X,
} from "lucide-react";
import {
  type AccountInfo,
  type BrowserAccounts,
  type SignedInAccount,
  getGetAccountQueryKey,
  useAddAccount,
  useLabelAccount,
  useRemoveAccount,
  useSignOut,
  useSwitchAccount,
} from "@/lib/api/generated";
import { SearchField } from "@/ui/molecules/fields";
import { ApiError } from "@/lib/api/request";
import { Button, Icon, IconButton, Input, Label } from "@/ui/atoms";

const channel =
  typeof window !== "undefined" && "BroadcastChannel" in window
    ? new BroadcastChannel("ai-gateway-session")
    : null;

export function useSessionChanges() {
  useEffect(() => {
    function changed() {
      location.replace("/");
    }
    channel?.addEventListener("message", changed);
    return () => channel?.removeEventListener("message", changed);
  }, []);
}

function name(account: SignedInAccount) {
  return (
    account.label ||
    account.name ||
    account.email ||
    "Account " + account.id.slice(0, 6)
  );
}

function Identity({
  account,
  trigger = false,
}: {
  account: SignedInAccount;
  trigger?: boolean;
}) {
  const title = name(account);
  const subtitle = [account.email, account.name].find(
    (value) => value && value !== title,
  );
  const expires = new Date(account.expires * 1000).toLocaleTimeString(
    undefined,
    { hour: "numeric", minute: "2-digit" },
  );
  return (
    <>
      <span className="account-avatar" aria-hidden>
        {Array.from(title.trim())[0]?.toUpperCase()}
      </span>
      <span className="account-id">
        <strong>{title}</strong>
        <small>
          {subtitle ||
            (trigger ? "Switch account" : "Signed in until " + expires)}
        </small>
      </span>
    </>
  );
}

function useBrowserActions(session: BrowserAccounts) {
  const client = useQueryClient();
  const options = {
    request: { headers: { "X-CSRF-Token": session.csrf_token } },
  };
  const add = useAddAccount(options);
  const select = useSwitchAccount(options);
  const remove = useRemoveAccount(options);
  const edit = useLabelAccount(options);
  const logout = useSignOut(options);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const perform = async (
    action: () => Promise<unknown>,
    destination?: string,
  ) => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await action();
      if (destination) {
        await client.cancelQueries();
        client.clear();
        channel?.postMessage("changed");
        location.replace(destination);
      } else setBusy(false);
    } catch (e) {
      if (e instanceof ApiError && [401, 403].includes(e.status)) {
        location.replace("/");
        return;
      }
      setError(
        e instanceof ApiError
          ? e.message
          : "Couldn’t update this sign-in. Please try again.",
      );
      setBusy(false);
    }
  };
  return {
    busy,
    error,
    add: (create_account = false) =>
      perform(async () => {
        const { redirect } = await add.mutateAsync({
          data: { create_account },
        });
        location.assign(redirect);
      }),
    select: (account_id: string) =>
      perform(
        () => select.mutateAsync({ data: { account_id } }),
        "/account/workspaces",
      ),
    remove: (account_id: string) =>
      perform(
        () => remove.mutateAsync({ data: { account_id } }),
        account_id === session.active_account ? "/" : "/account/workspaces",
      ),
    logout: () => perform(() => logout.mutateAsync(), "/"),
    label: (accountId: string, label: string, done: () => void) =>
      perform(async () => {
        await edit.mutateAsync({ accountId, data: { label } });
        await client.invalidateQueries({ queryKey: getGetAccountQueryKey() });
        done();
      }),
  };
}

function Registration({
  actions,
}: {
  actions: ReturnType<typeof useBrowserActions>;
}) {
  return (
    <div className="account-registration">
      <p>
        This sign-in isn’t registered yet. Create an account to use it here.
      </p>
      <Button
        variant="primary"
        disabled={actions.busy}
        onClick={() => void actions.add(true)}
      >
        Create account
      </Button>
    </div>
  );
}

// With no active account, choosing a remaining sign-in is always explicit.
export function ChooseAccount({ session }: { session: BrowserAccounts }) {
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
      <Button disabled={actions.busy} onClick={() => void actions.add()}>
        <Icon icon={UserPlus} />
        Add account
      </Button>
      <Button
        variant="quiet"
        disabled={actions.busy}
        onClick={() => void actions.logout()}
      >
        Sign out of all accounts
      </Button>
      {actions.error && <p role="alert">{actions.error}</p>}
    </>
  );
}

function AccountDialog({
  session,
  close,
  registrationRequired,
}: {
  session: AccountInfo;
  close: () => void;
  registrationRequired: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [search, setSearch] = useState("");
  const [editing, setEditing] = useState("");
  const actions = useBrowserActions(session);
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  const busy = actions.busy;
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
    <dialog
      ref={dialog}
      className="account-dialog"
      aria-label="Switch account"
      onClose={close}
    >
      <header className="dialog-heading">
        <h2>Switch account</h2>
        <IconButton
          label="Close accounts"
          variant="quiet"
          disabled={busy}
          icon={X}
          onClick={() => dialog.current?.close()}
        />
      </header>
      <p>
        Switching changes the active account in every AI Gateway tab on this
        browser.
      </p>
      {registrationRequired && <Registration actions={actions} />}
      {profiles.length > 1 && (
        <SearchField
          label="Find account"
          value={search}
          disabled={busy || !!editing}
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
                  label={"Label " + title}
                  variant="quiet"
                  disabled={busy}
                  onClick={() => setEditing(a.id)}
                />
                <IconButton
                  icon={LogOut}
                  label={"Sign out of " + title}
                  variant="quiet"
                  disabled={busy}
                  onClick={() => void actions.remove(a.id)}
                />
              </div>
              {editing === a.id && (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    const label = String(
                      new FormData(e.currentTarget).get("label") ?? "",
                    );
                    void actions.label(a.id, label, () => {
                      setEditing("");
                      setSearch("");
                    });
                  }}
                >
                  <Label>
                    Account label
                    <Input
                      name="label"
                      maxLength={50}
                      autoFocus
                      defaultValue={a.label ?? ""}
                      placeholder="e.g. Personal or Work"
                      autoComplete="off"
                    />
                  </Label>
                  <small>Only for this sign-in. Leave blank to reset.</small>
                  <div className="actions">
                    <Button
                      type="button"
                      variant="quiet"
                      disabled={busy}
                      onClick={() => setEditing("")}
                    >
                      Cancel
                    </Button>
                    <Button type="submit" variant="primary" disabled={busy}>
                      Save label
                    </Button>
                  </div>
                </form>
              )}
            </li>
          );
        })}
      </ul>
      {actions.error && <p role="alert">{actions.error}</p>}
      <div className="account-actions">
        <Button
          variant="primary"
          disabled={busy}
          onClick={() => void actions.add()}
        >
          <Icon icon={UserPlus} />
          Add account
        </Button>
        <Button
          variant="quiet"
          disabled={busy}
          onClick={() => void actions.logout()}
        >
          {profiles.length > 1 ? "Sign out of all accounts" : "Sign out"}
        </Button>
      </div>
    </dialog>
  );
}

export function useAccountSwitcher(session?: AccountInfo, disabled = false) {
  useSessionChanges();
  const [open, setOpen] = useState(false);
  const [registrationRequired, setRegistrationRequired] = useState(false);
  const [notice, setNotice] = useState("");
  const active = session?.accounts.find((a) => a.id === session.active_account);
  useEffect(() => {
    if (!session) return;
    const url = new URL(location.href);
    const event = url.searchParams.get("account");
    if (!event) return;
    url.searchParams.delete("account");
    history.replaceState(null, "", url);
    if (event === "connected") {
      channel?.postMessage("changed");
      setNotice("Account connected.");
    } else if (event === "cancelled")
      setNotice("Sign-in cancelled. Your accounts are unchanged.");
    else if (event === "registration-required") {
      setRegistrationRequired(true);
      setOpen(true);
    }
  }, [session]);
  return {
    notice,
    trigger: active && (
      <Button
        className="account-trigger"
        variant="quiet"
        aria-label="Switch account"
        title={"Switch account · " + name(active)}
        aria-haspopup="dialog"
        disabled={disabled}
        onClick={() => setOpen(true)}
      >
        <Identity account={active} trigger />
        <Icon icon={ChevronsUpDown} />
      </Button>
    ),
    dialog: session && open && (
      <AccountDialog
        session={session}
        registrationRequired={registrationRequired}
        close={() => {
          setOpen(false);
          setRegistrationRequired(false);
        }}
      />
    ),
  };
}
