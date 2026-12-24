"use client";

import type { Context } from "@/components/workspace/context";
import { useConnectionCheck } from "./account-update";
import { ConnectionCheck } from "./connection-check";

export function SavedConnectionCheck({
  ctx,
  account,
  disabled = false,
}: Readonly<{
  ctx: Pick<Context, "options" | "busy">;
  account: string;
  disabled?: boolean;
}>) {
  const state = useConnectionCheck(ctx, account);
  return (
    <ConnectionCheck
      state={state}
      disabled={ctx.busy || disabled}
      onCheck={() => void state.check()}
    />
  );
}
