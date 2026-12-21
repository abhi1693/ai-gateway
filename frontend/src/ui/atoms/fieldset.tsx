import type { ComponentProps, ReactNode } from "react";

export function Fieldset({
  legend,
  children,
  ...props
}: ComponentProps<"fieldset"> & { legend?: ReactNode }) {
  return (
    <fieldset {...props}>
      {legend != null && <legend>{legend}</legend>}
      {children}
    </fieldset>
  );
}
