import type { ComponentProps, ReactNode } from "react";
import { Input, Label } from "../atoms";

export function Checkbox({
  children,
  className,
  ...props
}: Omit<ComponentProps<typeof Input>, "type" | "children"> & {
  children?: ReactNode;
}) {
  const input = (
    <Input
      {...props}
      type="checkbox"
      className={
        children == null && className
          ? "ui-checkbox " + className
          : "ui-checkbox"
      }
    />
  );
  if (children == null) return input;
  return (
    <Label className={className ? "check " + className : "check"}>
      {input}
      {children}
    </Label>
  );
}
