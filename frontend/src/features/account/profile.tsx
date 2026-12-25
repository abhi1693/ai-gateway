"use client";

import { Summary as CostSummary } from "@/features/costs/summary";
import { CircleUserRound } from "lucide-react";
import { Account } from "@/features/workspace/account";
import { Icon } from "@/ui/atoms";
import { Report } from "./activity/report";
import { TokenInventory } from "./token-inventory";

export function Profile() {
  return (
    <Account title="Profile">
      {(ctx) => (
        <div className="profile-layout">
          <header className="profile-identity">
            <Icon icon={CircleUserRound} />
            <div>
              <h2>
                {ctx.data.accounts.find((a) => a.id === ctx.data.active_account)
                  ?.label ||
                  ctx.data.name ||
                  "Personal account"}
              </h2>
              <small>
                {ctx.data.email ||
                  ctx.data.workspaces.length +
                    " " +
                    (ctx.data.workspaces.length === 1
                      ? "workspace"
                      : "workspaces")}
              </small>
            </div>
          </header>
          <CostSummary workspace={false} />
          <Report ctx={ctx} profile />
          <TokenInventory account={ctx.account} />
        </div>
      )}
    </Account>
  );
}
