"use client";

import type { SignedInAccount } from "@/lib/api/generated";
import { name } from "./browser-session";

export function Identity({
  account,
  trigger = false,
}: Readonly<{
  account: SignedInAccount;
  trigger?: boolean;
}>) {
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
