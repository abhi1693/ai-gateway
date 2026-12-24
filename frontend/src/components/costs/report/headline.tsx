"use client";

import { ArrowRight } from "lucide-react";
import { Button, Icon } from "@/ui/atoms";
import type { Spend } from "@/lib/api/generated";
import { number } from "@/components/monitoring/format";
import { usd, known } from "@/components/costs/shared";
import type { Update } from "./filters";

export function Headline({
  s,
  update,
}: Readonly<{ s: Spend; update: Update }>) {
  return (
    <div className="cost-headline">
      <dl>
        <div>
          <dt>Known API spend</dt>
          <dd>{known(s)}</dd>
        </div>
        <div>
          <dt>Provider reported</dt>
          <dd>{usd(s.reported)}</dd>
        </div>
        <div>
          <dt>Estimated</dt>
          <dd>{usd(s.estimated)}</dd>
        </div>
        <div>
          <dt>Reserved</dt>
          <dd>{usd(s.reserved)}</dd>
        </div>
        <div>
          <dt>Fully priced</dt>
          <dd>
            {s.metered ? number(s.priced) + " / " + number(s.metered) : "—"}
          </dd>
        </div>
      </dl>
      <div className="cost-meta">
        <span>{number(s.calls)} provider calls</span>
        {!!s.subscription && (
          <span>
            {number(s.subscription)} subscription ·{" "}
            {number(s.subscription_tokens)} tokens
          </span>
        )}
        {!!s.local && (
          <span>
            {number(s.local)} local · {number(s.local_tokens)} tokens
          </span>
        )}
        {s.internal != null && (
          <span>
            Local allocation {usd(s.internal)} · {s.internal_samples} of{" "}
            {s.local} calls
          </span>
        )}
        {s.pending > 0 && <span>{number(s.pending)} pending</span>}
        {s.unresolved > 0 && (
          <Button
            variant="quiet"
            className="cost-action"
            onClick={() => update({ state: "unresolved" }, "calls")}
          >
            Review {s.unresolved} unresolved <Icon icon={ArrowRight} />
          </Button>
        )}
      </div>
    </div>
  );
}
