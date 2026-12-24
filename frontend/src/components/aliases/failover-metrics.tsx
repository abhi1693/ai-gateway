import { DetailList } from "@/ui/templates/detail";
import type { FailoverMetrics as Metrics } from "@/lib/api/generated";
import { label, ms, number, usd } from "@/components/monitoring/format";

function rate(count: number, total: number) {
  return total
    ? number((100 * count) / total) +
        "% · " +
        number(count) +
        " / " +
        number(total)
    : "—";
}

export function FailoverMetrics({
  metrics: m,
}: Readonly<{ metrics?: Metrics | null }>) {
  if (!m) return null;
  return (
    <>
      <h3>Failover</h3>
      <DetailList
        className="facts"
        items={[
          ["Primary failure rate", rate(m.primary_failures, m.primary_calls)],
          ["Requests using a fallback", rate(m.fallback_requests, m.requests)],
          ["Successful failovers", rate(m.recovered, m.switched)],
          ["Kept on fallback", number(m.session_hits)],
          [
            "Average time before switching",
            m.switched ? ms(m.extra_ms / m.switched) : "—",
          ],
          ["Cost of failed attempts", m.switched ? usd(m.extra_usd) : "—"],
        ]}
      />
      {Object.keys(m.reasons).length > 0 && (
        <>
          <h4>Failure and skip reasons</h4>
          <DetailList
            className="facts"
            items={Object.entries(m.reasons)
              .sort(([, a], [, b]) => b - a)
              .map(([key, count]) => [label(key), number(count)])}
          />
        </>
      )}
    </>
  );
}
