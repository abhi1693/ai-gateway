"use client";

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
  const percent = Number(((100 * used) / limit).toFixed(9));
  const tone =
    used >= limit
      ? "limit"
      : percent >= 90
        ? "high"
        : percent >= 80
          ? "warning"
          : "normal";

  const pct = (n: number) =>
    n > 0 && n < 0.1
      ? "<0.1%"
      : n.toLocaleString(undefined, { maximumFractionDigits: 1 }) + "%";
  const status = quota
    ? used >= limit
      ? "At limit"
      : ""
    : used > limit
      ? pct(percent - 100) + " over"
      : used === limit
        ? "At limit"
        : percent > 99.94
          ? "<100% used"
          : pct(percent) + " used";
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
