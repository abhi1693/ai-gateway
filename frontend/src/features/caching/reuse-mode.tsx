import type { Defaults } from "@/lib/api/generated";
import { Select } from "@/ui/molecules";
import { Field } from "@/ui/molecules/fields";
import { modes } from "./policy";

export function ReuseMode({
  value,
  inherited,
  change,
}: Readonly<{
  value: Defaults["mode"];
  inherited: keyof typeof modes;
  change: (next: Defaults["mode"]) => void;
}>) {
  return (
    <Field
      label="Reuse mode"
      hint={
        (value ?? inherited) === "exact"
          ? "Combine simultaneous requests and reuse matching answers."
          : "Share a generation only while requests overlap. Discard the answer afterwards."
      }
    >
      {(p) => (
        <Select
          {...p}
          value={value ?? "inherit"}
          onChange={(e) =>
            change(
              e.target.value === "inherit"
                ? null
                : (e.target.value as Defaults["mode"]),
            )
          }
        >
          <option value="inherit">Inherit · {modes[inherited]}</option>
          {Object.entries(modes).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </Select>
      )}
    </Field>
  );
}
