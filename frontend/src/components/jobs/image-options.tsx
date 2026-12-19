import type { JobModalities } from "@/lib/api/generated";
import { Select } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import type { ImageSettings } from "./attachments";

function dimensions(value: string) {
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
  onChange,
}: {
  variants: JobModalities[];
  value: ImageSettings;
  disabled: boolean;
  onChange: (settings: ImageSettings) => void;
}) {
  const sizes = [...new Set(variants.flatMap((v) => v.image_sizes))];
  const qualities = [
    ...new Set(
      variants
        .filter((v) => !value.size || v.image_sizes.includes(value.size))
        .flatMap((v) => v.image_qualities),
    ),
  ];

  return (
    <>
      {sizes.length > 0 && (
        <Field label="Image size">
          {(props) => (
            <Select
              {...props}
              value={value.size ?? ""}
              disabled={disabled}
              onChange={(event) => {
                const size = event.target.value;
                const quality = value.quality;
                onChange({
                  ...(size ? { size } : {}),
                  ...(quality &&
                  variants.some(
                    (v) =>
                      (!size || v.image_sizes.includes(size)) &&
                      v.image_qualities.includes(quality),
                  )
                    ? { quality }
                    : {}),
                });
              }}
            >
              <option value="">Automatic</option>
              {sizes.map((size) => (
                <option key={size} value={size}>
                  {dimensions(size)}
                </option>
              ))}
            </Select>
          )}
        </Field>
      )}
      {qualities.length > 0 && (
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
                  ...(quality ? { quality } : {}),
                });
              }}
            >
              <option value="">Automatic</option>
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
