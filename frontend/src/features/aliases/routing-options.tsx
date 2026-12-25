import { Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Checkbox } from "@/ui/molecules/fields";
import type { EditorProps } from "./controls";
import { scored } from "./strategies";

export function RoutingOptions({
  alias,
  change,
  models,
}: EditorProps & { models: string[] }) {
  const { strategy = "direct", fallback_model: fallback } = alias;
  if (!scored(strategy)) return null;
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
      <Checkbox
        name="prefer"
        checked={!!alias.prefer_subscriptions}
        onChange={(e) => change({ prefer_subscriptions: e.target.checked })}
      >
        Prefer eligible subscriptions before comparing scores
      </Checkbox>
    </div>
  );
}
