import type { UsageCell } from "@/lib/api/generated";
import { number } from "@/features/monitoring/format";
import { display, type Metric } from "./analysis";

function segments(row: UsageCell, metric: Metric) {
  if (metric !== "tokens" || !row.tokens) return [];
  const cached = Math.min(row.cached ?? 0, row.input_tokens ?? 0);
  return [(row.input_tokens ?? 0) - cached, cached, row.output_tokens ?? 0].map(
    (v) => (100 * v) / (row.tokens ?? 1),
  );
}

export function Rankings({
  rows,
  metric,
  limit = 6,
}: Readonly<{ rows: UsageCell[]; metric: Metric; limit?: number }>) {
  const ranked = rows
    .filter((r) => r[metric] != null)
    .sort((a, b) => Number(b[metric]) - Number(a[metric]));
  const max = Number(ranked[0]?.[metric]) || 1;
  if (!ranked.length)
    return <small>No reported {metric} for these calls.</small>;
  return (
    <>
      {metric === "tokens" && (
        <div className="usage-key">
          <span>Input</span>
          <span>Cached input</span>
          <span>Output</span>
        </div>
      )}
      <ol className="usage-bars">
        {ranked.slice(0, limit).map((r) => {
          const parts = segments(r, metric);
          const name = [r.label ?? "Unattributed", r.column]
            .filter(Boolean)
            .join(" · ");
          return (
            <li key={JSON.stringify([r.label, r.column])}>
              <span>{name}</span>
              <strong>{display(r, metric)}</strong>
              <div
                className="usage-track"
                title={
                  metric === "tokens"
                    ? `Input (including cached) ${number(r.input_tokens)}, cached ${number(r.cached)}, output ${number(r.output_tokens)}`
                    : undefined
                }
              >
                <div style={{ width: (100 * Number(r[metric])) / max + "%" }}>
                  {parts.map((width, i) => (
                    <i
                      key={["input", "cached", "output"][i]}
                      style={{ width: width + "%" }}
                    />
                  ))}
                </div>
              </div>
            </li>
          );
        })}
      </ol>
      {ranked.length > limit && (
        <small>
          Top {limit} of {number(ranked.length)} by {metric}
        </small>
      )}
    </>
  );
}
