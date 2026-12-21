import { Label, Select } from "@/ui/atoms";
import { Checkbox } from "@/ui/molecules/fields";
import type { EditorProps } from "./controls";
import { scored } from "./strategies";

export function RoutingOptions({
  alias,
  change,
  models,
}: EditorProps & { models: string[] }) {
  const { strategy = "direct", targets, fallback_model: fallback } = alias;
  if (strategy === "direct" && !targets[0]?.alias) return null;
  return (
    <div className="alias-routing-options">
      {(strategy === "fastest" || strategy === "highest_throughput") && (
        <Label>
          Fallback when no model has measurements
          <Select
            id="fallback-model"
            name="fallback"
            value={fallback ?? ""}
            onChange={(e) => change({ fallback_model: e.target.value || null })}
          >
            <option value="">None · require 24h measurements</option>
            {fallback && !models.includes(fallback) && (
              <option disabled value={fallback}>
                {fallback} · Unavailable
              </option>
            )}
            {models.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </Select>
        </Label>
      )}
      {!(strategy === "failover" && alias.require_primary) && (
        <Checkbox
          checked={alias.retry_rate_limits !== false}
          onChange={(e) => change({ retry_rate_limits: e.target.checked })}
        >
          Try another eligible target after a provider rate limit (HTTP 429)
        </Checkbox>
      )}
      {scored(strategy) && (
        <Checkbox
          name="prefer"
          checked={!!alias.prefer_subscriptions}
          onChange={(e) => change({ prefer_subscriptions: e.target.checked })}
        >
          Prefer eligible subscriptions before comparing scores
        </Checkbox>
      )}
    </div>
  );
}
