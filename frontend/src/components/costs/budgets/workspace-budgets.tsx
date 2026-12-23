"use client";

import { Workspace } from "@/components/workspace/workspace";
import { BudgetPage } from "./budget-page";

export function WorkspaceBudgets() {
  return (
    <Workspace title="Budgets" customHeader>
      {(ctx) => <BudgetPage ctx={ctx} />}
    </Workspace>
  );
}
