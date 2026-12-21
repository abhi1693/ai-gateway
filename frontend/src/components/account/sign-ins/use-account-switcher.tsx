"use client";

import { useEffect, useState } from "react";
import { ChevronsUpDown } from "lucide-react";
import type { AccountInfo } from "@/lib/api/generated";
import { Button, Icon } from "@/ui/atoms";
import { channel, useSessionChanges, name } from "./browser-session";
import { Identity } from "./identity";
import { AccountDialog } from "./account-dialog";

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
