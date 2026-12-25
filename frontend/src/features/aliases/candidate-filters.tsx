import { Input, Label } from "@/ui/atoms";
import type { EditorProps } from "./controls";
import { limits, limitKeys } from "./policy";

const maximums = {
  max_cost_usd: 100000,
  max_latency_ms: 3600000,
  min_success_pct: 100,
  min_context: 10000000000,
  min_quality: 100,
};

export function CandidateFilters({ alias, change }: Readonly<EditorProps>) {
  return (
    <section className="alias-card">
      <h2>Model requirements</h2>
      <small>
        Models with missing data for a requirement are excluded. Latency and
        success use the last 24 hours.
      </small>
      {limitKeys.map((k) => (
        <Label key={k}>
          {limits[k]}
          <Input
            id={k}
            name={k}
            type="number"
            placeholder="No limit"
            min={k === "min_context" || k === "max_latency_ms" ? 1 : 0}
            step={k === "min_context" || k === "max_latency_ms" ? 1 : "any"}
            max={maximums[k]}
            defaultValue={alias[k] ?? ""}
            onChange={(e) =>
              change({
                [k]: e.target.value === "" ? null : Number(e.target.value),
              })
            }
          />
        </Label>
      ))}
      {alias.max_cost_usd != null && (
        <small>
          Estimated cost uses base rates and the output limit. Provider charges
          may differ.
        </small>
      )}
    </section>
  );
}
