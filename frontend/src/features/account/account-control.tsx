"use client";

import { organizationHref } from "@/lib/navigation";
import { CircleUserRound, LogOut } from "lucide-react";
import { useState } from "react";
import type { AccountInfo } from "@/lib/api/generated";
import { Button, Icon, Link } from "@/ui/atoms";
import { usePicker } from "@/ui/organisms/picker";
import { useEndSession } from "./session";

function Avatar({ account }: Readonly<{ account: AccountInfo }>) {
  const [failed, setFailed] = useState(false);
  if (account.avatar_url && !failed) {
    return (
      <img
        className="account-avatar"
        src={account.avatar_url}
        alt=""
        referrerPolicy="no-referrer"
        onError={() => setFailed(true)}
      />
    );
  }
  const words = (account.name || account.email || "").trim().split(/\s+/);
  const initials = [words[0], words.length > 1 ? words.at(-1) : ""]
    .map((word) => Array.from(word || "")[0])
    .join("")
    .toUpperCase();
  return (
    <span className="account-avatar" aria-hidden>
      {initials || <Icon icon={CircleUserRound} />}
    </span>
  );
}

export function AccountControl({
  account,
  disabled,
}: Readonly<{ account: AccountInfo; disabled: boolean }>) {
  const { busy, leave } = useEndSession(account.csrf_token);
  const { rootProps, triggerProps, navigate, open, id } = usePicker();
  const title = account.name || account.email || "Signed in";
  return (
    <div className="account-control" {...rootProps}>
      <Button
        {...triggerProps}
        variant="quiet"
        className="user-trigger"
        aria-label="User menu"
        title={title}
      >
        <Avatar key={account.avatar_url} account={account} />
      </Button>
      {open && (
        <div id={id} className="scope-menu">
          <div className="account-id">
            <strong>{title}</strong>
            {account.email && account.email !== title && (
              <small>{account.email}</small>
            )}
          </div>
          {account.account.role !== "billing" && (
            <Link onKeyDown={navigate} href={organizationHref("/profile")}>
              <Icon icon={CircleUserRound} />
              Profile
            </Link>
          )}
          <Button
            variant="quiet"
            onKeyDown={navigate}
            disabled={disabled}
            aria-busy={busy}
            aria-disabled={busy || disabled}
            onClick={() => {
              if (!busy) void leave();
            }}
          >
            <Icon icon={LogOut} />
            Sign out
          </Button>
        </div>
      )}
    </div>
  );
}
