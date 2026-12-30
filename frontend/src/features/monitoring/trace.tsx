"use client";

import { Account } from "@/features/workspace/account";
import { Workspace } from "@/features/workspace/workspace";
import { TraceBody } from "./trace-body";

export function Trace({ account = false }: { account?: boolean }) {
  return account ? (
    <Account title="Logs" page="Request details" customHeader>
      {(ctx) => <TraceBody ctx={ctx} />}
    </Account>
  ) : (
    <Workspace title="Logs" page="Request details" customHeader>
      {(ctx) => <TraceBody ctx={ctx} />}
    </Workspace>
  );
}
