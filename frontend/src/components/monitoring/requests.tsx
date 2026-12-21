"use client";

import { Account } from "@/components/workspace/account";
import { Workspace } from "@/components/workspace/workspace";
import { RequestHistory } from "./request-history";

export function Requests({ account = false }: { account?: boolean }) {
  return account ? (
    <Account title="Logs">{(ctx) => <RequestHistory ctx={ctx} />}</Account>
  ) : (
    <Workspace title="Logs">{(ctx) => <RequestHistory ctx={ctx} />}</Workspace>
  );
}
