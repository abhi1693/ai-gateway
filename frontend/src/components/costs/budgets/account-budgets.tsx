"use client";

import { Account } from "@/components/workspace/account";
import { BudgetPage } from "./budget-page";

export function AccountBudgets() {
  return (
    <Account title="Budgets" customHeader>
      {(ctx) => <BudgetPage ctx={ctx} />}
    </Account>
  );
}
