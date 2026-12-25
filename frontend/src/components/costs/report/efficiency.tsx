"use client";

import { DetailList } from "@/ui/organisms/detail";
import { Disclosure } from "@/ui/molecules/disclosure";
import type { Spend } from "@/lib/api/generated";
import { number, ms } from "@/components/monitoring/format";
import { usd } from "@/components/costs/shared";

export function Efficiency({ s }: Readonly<{ s: Spend }>) {
  return (
    <Disclosure
      className="account-panel cost-efficiency"
      summary="Efficiency and overhead"
    >
      <DetailList
        className="cost-facts"
        items={[
          ["Per completed request", usd(s.per_completed)],
          ["Per accepted result", usd(s.per_accepted)],
          ["Completed", number(s.completed)],
          ["Accepted / rated", number(s.accepted) + " / " + number(s.rated)],
          ["Mean completion time", ms(s.mean_ms)],
          ["Recovered requests", number(s.recovered)],
          ["Failed calls", usd(s.failed)],
          ["Retries", usd(s.retries)],
          ["Classifier", usd(s.classifiers)],
          ["Evaluator", usd(s.evaluators)],
          ["Evaluations", usd(s.evaluation)],
          ["Estimated prompt cache savings", usd(s.savings)],
        ]}
      />
      <small>
        Categories can overlap. Per-result costs require complete API pricing
        across the whole request. Accepted results also require feedback for
        every completed request.
      </small>
    </Disclosure>
  );
}
