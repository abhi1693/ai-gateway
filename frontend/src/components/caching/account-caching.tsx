"use client";

import { Account } from "@/components/workspace/account";
import type { AccountContext } from "@/components/workspace/context";
import { useGetAccountCaching } from "@/lib/api/generated";
import { DefaultsForm } from "./defaults-form";
import { LoadState } from "./load-state";

function AccountSettings({ ctx }: Readonly<{ ctx: AccountContext }>) {
  const query = useGetAccountCaching({ query: { refetchOnReconnect: false } });
  if (!query.data) return <LoadState query={query} />;
  return <DefaultsForm ctx={ctx} config={query.data} />;
}

export function AccountCaching() {
  return (
    <Account
      title="Caching"
      description="These defaults apply to all your workspaces, including new ones."
    >
      {(ctx) => <AccountSettings ctx={ctx} />}
    </Account>
  );
}
