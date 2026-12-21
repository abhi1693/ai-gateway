import type { ComponentProps } from "react";
import { Input } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import { amountPattern } from "./shared";

export function AmountField({
  label,
  ...props
}: {
  label: string;
} & Pick<
  ComponentProps<typeof Input>,
  "disabled" | "defaultValue" | "placeholder" | "onChange"
>) {
  return (
    <Field label={label}>
      {(field) => (
        <Input
          {...field}
          {...props}
          name="amount"
          inputMode="decimal"
          pattern={amountPattern}
          required
        />
      )}
    </Field>
  );
}
