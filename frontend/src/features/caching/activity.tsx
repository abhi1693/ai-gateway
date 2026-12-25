import { Activity as Chart } from "lucide-react";
import type { ConnectionInfo } from "@/lib/api/generated";
import { Disclosure } from "@/ui/molecules/disclosure";
import { DetailList, DetailSection } from "@/ui/organisms/detail";

const format = (n: number) => n.toLocaleString("en-US");
const money = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 8,
});

export function Activity({
  connections,
}: Readonly<{ connections: ConnectionInfo[] }>) {
  const sum = (read: (c: ConnectionInfo) => number | undefined) =>
    connections.reduce((n, c) => n + (read(c) ?? 0), 0);
  const hits = sum((c) => c.activity.hits),
    misses = sum((c) => c.activity.misses);
  const shared = sum((c) => c.activity.coalesced);
  const avoided = hits + shared,
    known = avoided - sum((c) => c.activity.unpriced);
  const rate =
    hits + misses
      ? (hits / (hits + misses)).toLocaleString("en-US", {
          style: "percent",
          maximumFractionDigits: 1,
        })
      : "—";
  const bypasses = new Map<string, number>();
  for (const c of connections)
    for (const [reason, count] of Object.entries(c.activity.bypasses ?? {})) {
      bypasses.set(reason, (bypasses.get(reason) ?? 0) + count);
    }
  return (
    <DetailSection
      title="Response activity"
      icon={Chart}
      action={<span>This router · Since startup</span>}
    >
      <div className="cache-stats cache-metrics">
        {[
          ["Hit rate", rate, "Hits ÷ (hits + misses)"],
          [
            "Cache hits",
            format(hits),
            format(misses) + (misses === 1 ? " miss" : " misses"),
          ],
          ["Shared requests", format(shared), "Joined a live request"],
          [
            "Provider calls avoided",
            format(avoided),
            "Hits and shared requests",
          ],
        ].map(([label, count, note]) => (
          <div key={label}>
            <small>{label}</small>
            <strong>{count}</strong>
            <small>{note}</small>
          </div>
        ))}
      </div>
      <Disclosure
        className="detail-more"
        summary="Costs, bypasses and provider reuse"
      >
        <DetailList
          items={[
            [
              "Estimated cost avoided",
              known
                ? money.format(sum((c) => Number(c.activity.avoided_usd ?? 0)))
                : "—",
            ],
            [
              "Pricing coverage",
              format(known) +
                " of " +
                format(avoided) +
                (avoided === 1 ? " avoided call" : " avoided calls"),
            ],
            ["Refreshes", format(sum((c) => c.activity.refreshes))],
            [
              "Bypasses",
              format([...bypasses.values()].reduce((a, b) => a + b, 0)),
            ],
            ["Cache errors", format(sum((c) => c.activity.errors))],
            ["Evictions", format(sum((c) => c.usage.evictions))],
            ["Expirations", format(sum((c) => c.usage.expirations))],
            [
              "Provider prompt reads",
              format(sum((c) => c.activity.prompt_reads)) + " tokens",
            ],
            [
              "Provider prompt writes",
              format(sum((c) => c.activity.prompt_writes)) + " tokens",
            ],
            ["Classifier hits", format(sum((c) => c.activity.classifier_hits))],
          ]}
        />
        {!!bypasses.size && (
          <>
            <h3>Bypass reasons</h3>
            <DetailList
              items={[...bypasses].map(([reason, count]) => [
                reason.replaceAll("_", " "),
                format(count),
              ])}
            />
          </>
        )}
      </Disclosure>
    </DetailSection>
  );
}
