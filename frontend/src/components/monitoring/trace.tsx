"use client";

import { Account } from "@/components/workspace/account";
import { Workspace } from "@/components/workspace/workspace";
import { TraceBody } from "./trace-body";

export function Trace({ account = false }: { account?: boolean }) {
  return account ? (
    <Account title="Logs" page="Request details">
      {(ctx) => <TraceBody ctx={ctx} />}
    </Account>
  ) : (
    <Workspace title="Logs" page="Request details">
      {(ctx) => <TraceBody ctx={ctx} />}
    </Workspace>
  );
}
