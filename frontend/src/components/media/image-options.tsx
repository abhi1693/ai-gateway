import type { ImageProfile } from "@/lib/api/generated";
import { Select } from "@/ui/molecules";
import { Field } from "@/ui/molecules/fields";
import type { ImageSettings } from "./formats";
import { dimensions, sizeFieldLabel, sizeOption } from "./dimensions";

const qualityLabels: Record<string, string> = {
  low: "Low",
  medium: "Medium",
  high: "High",
  xhigh: "Extra high",
  max: "Maximum",
};

export function ImageOptions({
  variants,
  value,
  disabled,
  fixedSize = false,
  onChange,
}: Readonly<{
  variants: ImageProfile[];
  value: ImageSettings;
  disabled: boolean;
  fixedSize?: boolean;
  onChange: (settings: ImageSettings) => void;
}>) {
  const sizes = [
    ...new Set(
      variants.flatMap((v) => [
        ...v.image_sizes,
        ...(v.image_aspect_ratios ?? []),
      ]),
    ),
  ];
  const selected = value.size || value.aspect_ratio;
  const sizeLabel = sizeFieldLabel(sizes, value.aspect_ratio);
  const qualities = [
    ...new Set(
      variants
        .filter(
          (v) =>
            !selected ||
            v.image_sizes.includes(selected) ||
            v.image_aspect_ratios?.includes(selected),
        )
        .flatMap((v) => v.image_qualities),
    ),
  ];

  return (
    <>
      {(sizes.length > 0 || selected) && (
        <Field label={sizeLabel}>
          {(props) => (
            <Select
              {...props}
              value={selected ?? ""}
              disabled={disabled || fixedSize}
              onChange={(event) => {
                const size = event.target.value;
                onChange({
                  ...sizeOption(size),
                  ...(value.quality ? { quality: value.quality } : {}),
                });
              }}
            >
              <option value="">Automatic</option>
              {selected && !sizes.includes(selected) && (
                <option disabled value={selected}>
                  {dimensions(selected)} · Unavailable
                </option>
              )}
              {sizes.map((size) => (
                <option key={size} value={size}>
                  {dimensions(size)}
                </option>
              ))}
            </Select>
          )}
        </Field>
      )}
      {(qualities.length > 0 || value.quality) && (
        <Field label="Image quality">
          {(props) => (
            <Select
              {...props}
              value={value.quality ?? ""}
              disabled={disabled}
              onChange={(event) => {
                const quality = event.target.value;
                onChange({
                  ...(value.size ? { size: value.size } : {}),
                  ...(value.aspect_ratio
                    ? { aspect_ratio: value.aspect_ratio }
                    : {}),
                  ...(quality ? { quality } : {}),
                });
              }}
            >
              <option value="">Automatic</option>
              {value.quality && !qualities.includes(value.quality) && (
                <option disabled value={value.quality}>
                  {qualityLabels[value.quality] ?? value.quality} · Unavailable
                </option>
              )}
              {qualities.map((quality) => (
                <option key={quality} value={quality}>
                  {qualityLabels[quality] ?? quality}
                </option>
              ))}
            </Select>
          )}
        </Field>
      )}
    </>
  );
}
