"use client";

import { Account } from "@/components/workspace/account";
import { Report } from "./report";

export function AccountActivity() {
  return <Account title="Activity">{(ctx) => <Report ctx={ctx} />}</Account>;
}
