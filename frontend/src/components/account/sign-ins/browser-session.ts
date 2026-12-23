import { replacePage } from "@/lib/navigation";
import { confirmed, notifyError } from "@/components/notifications";
import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  type AccountInfo,
  type BrowserAccounts,
  type SignedInAccount,
  getGetAccountQueryKey,
  getGetBrowserAccountsQueryKey,
  useAddAccount,
  useLabelAccount,
  useRemoveAccount,
  useSignOut,
  useSwitchAccount,
} from "@/lib/api/generated";
import { ApiError } from "@/lib/api/request";

export const channel =
  typeof window !== "undefined" && "BroadcastChannel" in window
    ? new BroadcastChannel("ai-gateway-session")
    : null;

export function useSessionChanges() {
  const client = useQueryClient();
  useEffect(() => {
    function changed(event: MessageEvent) {
      if (event.data === "label") {
        // A rename doesn't switch identities or invalidate in-progress work.
        void client.invalidateQueries({ queryKey: getGetAccountQueryKey() });
        void client.invalidateQueries({
          queryKey: getGetBrowserAccountsQueryKey(),
        });
        return;
      }
      location.replace("/");
    }
    channel?.addEventListener("message", changed);
    return () => channel?.removeEventListener("message", changed);
  }, [client]);
}

export function name(account: SignedInAccount) {
  return (
    account.label ||
    account.name ||
    account.email ||
    "Account " + account.id.slice(0, 6)
  );
}

export function useBrowserActions(session: BrowserAccounts) {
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
  const [failure, setFailure] = useState<Error | null>(null);
  const clearError = () => setFailure(null);
  const perform = async (
    action: () => Promise<unknown>,
    destination?: string,
    confirmation?: string,
  ) => {
    if (busy) return;
    setBusy(true);
    clearError();
    try {
      await action();
      if (destination) {
        await client.cancelQueries();
        client.clear();
        channel?.postMessage("changed");
        replacePage(destination);
        if (confirmation) confirmed(confirmation);
      } else setBusy(false);
    } catch (e) {
      if (e instanceof ApiError && [401, 403].includes(e.status)) {
        location.replace("/");
        return;
      }
      if (e instanceof ApiError && e.status === 422) setFailure(e);
      else
        notifyError(
          e instanceof ApiError
            ? e.message
            : "Couldn’t update this sign-in. Please try again.",
        );
      setBusy(false);
    }
  };
  return {
    busy,
    error: failure?.message ?? "",
    invalid: failure instanceof ApiError && failure.status === 422,
    clearError,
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
        "Account signed out.",
      ),
    logout: () => perform(() => logout.mutateAsync(), "/"),
    label: (accountId: string, label: string, done: () => void) =>
      perform(async () => {
        await edit.mutateAsync({ accountId, data: { label } });
        const queryKey = getGetAccountQueryKey();
        // The write has committed. Don't redisplay the old label if a subsequent
        // background refresh is slow or unavailable.
        await client.cancelQueries({ queryKey });
        client.setQueryData<AccountInfo>(
          queryKey,
          (current) =>
            current && {
              ...current,
              accounts: current.accounts.map((a) =>
                a.id === accountId ? { ...a, label: label.trim() || null } : a,
              ),
            },
        );
        channel?.postMessage("label");
        done();
        void client.invalidateQueries({ queryKey });
      }),
  };
}
