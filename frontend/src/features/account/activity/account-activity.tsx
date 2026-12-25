"use client";

import { Account } from "@/features/workspace/account";
import { Report } from "./report";

export function AccountActivity() {
  return <Account title="Activity">{(ctx) => <Report ctx={ctx} />}</Account>;
}
