"use client";

import { useEffect, useState } from "react";
import { Gauge } from "lucide-react";
import { DetailSection } from "@/ui/templates/detail";
import type { Quota } from "@/lib/api/generated";
import { date } from "@/ui/date";
import { Limit } from "./limit";

export function AccountLimits({
  quota,
  subscription,
}: Readonly<{
  quota?: Quota | null;
  subscription: boolean;
}>) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  const hasResets = quota?.windows.some((w) => w.resets_at);
  useEffect(() => {
    if (!hasResets) return;
    const timer = setInterval(() => setNow(Date.now() / 1000), 15000);
    return () => clearInterval(timer);
  }, [hasResets]);
  return (
    <DetailSection
      title="Account limits"
      icon={Gauge}
      action={quota?.plan && <span>{quota.plan.toUpperCase()}</span>}
    >
      {quota?.ordinary_usage_allowed === false && (
        <strong>Provider reports ordinary usage is unavailable.</strong>
      )}
      {quota?.windows.length ? (
        <div className="usage-grid">
          {quota.windows.map((w, i) => (
            <Limit key={i} item={w} now={now} />
          ))}
        </div>
      ) : (
        <p className="detail-note">
          {subscription
            ? "Account limits are unavailable. Check the provider account or try again."
            : "No rate limits reported. Limits appear when the provider returns them with a request."}
        </p>
      )}
      {quota && (
        <div className="detail-foot">
          <small>
            {quota.model && "Reported for " + quota.model + " · "}Checked{" "}
            {date(quota.checked_at)}
          </small>
          {quota.reset_credits != null && (
            <span>Reset credits available · {quota.reset_credits}</span>
          )}
        </div>
      )}
    </DetailSection>
  );
}
