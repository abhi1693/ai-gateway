"use client";

import { usageSummary } from "./amount";
import type { BudgetStatus } from "@/lib/api/generated";
import { Progress } from "@/ui/atoms";
import { usd } from "@/components/costs/shared";

export function BudgetMeter({
  budget: b,
  name,
}: Readonly<{
  budget: BudgetStatus;
  name: string;
}>) {
  // Base the meter on settled spend. In-flight reservations have a separate column.
  const used = Number(b.spent);
  const limit = Number(b.limit_usd);
  return (
    <UsageMeter
      name={"Spend against " + name}
      used={used}
      limit={limit}
      amount={usd(b.spent) + " / " + usd(b.limit_usd)}
    />
  );
}
export function UsageMeter({
  name,
  used,
  limit,
  amount,
  quota = false,
}: Readonly<{
  name: string;
  used: number;
  limit: number;
  amount: string;
  quota?: boolean;
}>) {
  const { percent, tone, status } = usageSummary(used, limit, quota);
  return (
    <div className="budget-meter" data-tone={tone}>
      <div>
        <span>{amount}</span>
        <strong>{status}</strong>
      </div>
      <Progress
        label={name}
        value={percent}
        tone={tone}
        valueText={status ? amount + ", " + status : amount}
      />
    </div>
  );
}
