"use client";

import { Workspace } from "@/components/workspace/workspace";
import { BudgetPage } from "./budget-page";
import { SubscriptionBudgets } from "./subscription-budgets";

export function WorkspaceBudgets() {
  return (
    <Workspace title="Budgets" customHeader>
      {(ctx) => (
        <>
          <BudgetPage ctx={ctx} />
          <SubscriptionBudgets ctx={ctx} />
        </>
      )}
    </Workspace>
  );
}
