import type { FeatureFlags } from "@/lib/api/generated";
import { imageLabels } from "@/components/image-features";

export const labels = {
  structured_output: "Structured output (JSON)",
  web_search: "Web search",
  streaming: "Streaming",
  reasoning_effort: "Reasoning effort",
  ...imageLabels,
} satisfies Record<keyof FeatureFlags, string>;

export const keys = Object.keys(labels) as (keyof FeatureFlags)[];

export const status = (v: boolean) => (v ? "Allowed" : "Blocked");

export function dependency(key: keyof FeatureFlags, flags: FeatureFlags) {
  if (
    key !== "image_generation" &&
    Object.hasOwn(imageLabels, key) &&
    flags.image_generation === false
  )
    return "Blocked by image output setting";
  if (key === "image_mask" && flags.image_editing === false)
    return "Blocked by source image editing setting";
}

export function readFeatures(form: FormData) {
  const next: FeatureFlags = {};
  for (const k of keys) {
    const v = form.get(k);
    if (v === "allow" || v === "block") next[k] = v === "allow";
  }

  return next;
}
