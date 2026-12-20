import type { ImageProfile } from "@/lib/api/generated";
import { Select } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import type { ImageSettings } from "./attachments";

function dimensions(value: string) {
  if (value.includes(":")) return "Aspect ratio · " + value;
  const [width, height] = value.split("x").map(Number);
  const shape =
    width === height ? "Square" : width > height ? "Landscape" : "Portrait";
  return `${shape} · ${width} × ${height}`;
}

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
}: {
  variants: ImageProfile[];
  value: ImageSettings;
  disabled: boolean;
  fixedSize?: boolean;
  onChange: (settings: ImageSettings) => void;
}) {
  const sizes = [
    ...new Set(
      variants.flatMap((v) => [
        ...v.image_sizes,
        ...(v.image_aspect_ratios ?? []),
      ]),
    ),
  ];
  const selected = value.size || value.aspect_ratio;
  const sizeLabel = (
    sizes.length ? sizes.every((s) => s.includes(":")) : value.aspect_ratio
  )
    ? "Image aspect ratio"
    : sizes.some((s) => s.includes(":"))
      ? "Image size or aspect ratio"
      : "Image size";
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
                  ...(size.includes(":")
                    ? { aspect_ratio: size }
                    : size
                      ? { size }
                      : {}),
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
                const quality = event.target.value as ImageSettings["quality"];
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
