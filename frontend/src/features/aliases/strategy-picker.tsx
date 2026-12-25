import type { AliasStrategy } from "@/lib/api/generated";
import { Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { strategies } from "./strategies";

const groups = {
  "Choose a destination": ["direct", "failover"],
  "Share traffic": ["round_robin", "weighted_round_robin", "canary"],
  "Choose by task": ["intent"],
  "Rank available models": [
    "balanced",
    "lowest_cost",
    "fastest",
    "highest_quality",
    "highest_throughput",
    "custom",
  ],
} satisfies Record<string, AliasStrategy[]>;

const hints: Partial<Record<AliasStrategy, string>> = {
  direct: "One model or alias",
  failover: "Try backups",
  round_robin: "Take turns",
  weighted_round_robin: "Set shares",
  intent: "Classify the task",
};

export function StrategyPicker({
  strategy,
  change,
}: Readonly<{
  strategy: AliasStrategy;
  change: (s: AliasStrategy) => void;
}>) {
  return (
    <Label>
      Strategy
      <Select
        id="alias-strategy"
        value={strategy}
        onChange={(e) => change(e.currentTarget.value as AliasStrategy)}
      >
        {Object.entries(groups).map(([group, values]) => (
          <optgroup key={group} label={group}>
            {values.map((key) => (
              <option value={key} key={key}>
                {strategies[key]}
                {hints[key] && " · " + hints[key]}
              </option>
            ))}
          </optgroup>
        ))}
      </Select>
    </Label>
  );
}
