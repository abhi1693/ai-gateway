import type { FeatureFlags, ImageProfile, Alias } from "@/lib/api/generated";

export const imageLabels = {
  image_generation: "Image output",
  image_editing: "Source image editing",
  image_references: "Reference images",
  image_mask: "Edit masks",
} satisfies Partial<Record<keyof FeatureFlags & keyof Alias, string>>;

export const imageKeys = Object.keys(
  imageLabels,
) as (keyof typeof imageLabels)[];

export function imageSummary(flags: Alias | ImageProfile) {
  if ("image_generation" in flags && flags.image_generation === false)
    return "Blocked";
  return [
    "image_min_inputs" in flags && (flags.image_min_inputs ?? 0) > 0
      ? "Input image required"
      : "Generate",
    flags.image_editing !== false && "Edit",
    flags.image_references !== false && "References",
    flags.image_editing !== false && flags.image_mask !== false && "Masks",
    "image_preserve_unmasked" in flags &&
      flags.image_preserve_unmasked &&
      "Pixel protection",
  ]
    .filter(Boolean)
    .join(" · ");
}
