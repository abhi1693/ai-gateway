"use client";

import { Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import type { FeatureFlags } from "@/lib/api/generated";
import { labels, keys, status } from "./flags";

export function FeatureFields({
  compact = false,
  flags,
  base,
  busy,
}: Readonly<{
  flags?: FeatureFlags;
  compact?: boolean;
  base?: (key: keyof FeatureFlags) => boolean;
  busy: boolean;
}>) {
  return (
    <>
      {keys.map((k) => {
        function featureValue() {
          if (flags?.[k] == null) return "";
          return flags[k] ? "allow" : "block";
        }
        return (
          <Label key={k}>
            {labels[k]}
            <Select disabled={busy} name={k} defaultValue={featureValue()}>
              <option value="">
                {base
                  ? "Inherit · " + status(base(k))
                  : "Inherit from provider account"}
              </option>
              <option value="allow">Allow</option>
              <option value="block">Block</option>
            </Select>
          </Label>
        );
      })}
      {!compact && (
        <small className="wide">
          Image output is required for generation and edits. Masks also require
          source image editing. Only models with matching capabilities can run a
          job.
        </small>
      )}
      <small className="wide">
        Web search may share queries with external services and incur charges.
      </small>
    </>
  );
}
