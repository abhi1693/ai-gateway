import { Input } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import { duration, validTTL } from "./policy";

export function Lifetime({
  value,
  inherited,
  change,
}: Readonly<{
  value?: number | null;
  inherited: number;
  change: (value: number | null) => void;
}>) {
  return (
    <Field
      label="Time to live (seconds)"
      hint={
        value != null
          ? "Expires after " + duration(value) + "."
          : "Leave blank to inherit " + duration(inherited) + "."
      }
      error={
        !validTTL(value) ? "Enter a whole number from 1 to 86,400." : undefined
      }
    >
      {(p) => (
        <Input
          {...p}
          type="number"
          min={1}
          max={86400}
          placeholder={String(inherited)}
          value={value ?? ""}
          onChange={(e) =>
            change(e.target.value === "" ? null : e.target.valueAsNumber)
          }
        />
      )}
    </Field>
  );
}
