import type { ComponentProps } from "react";
import { type Variant, classes } from "./button-styles";

export function Button({
  variant = "secondary",
  type = "button",
  className,
  ...props
}: ComponentProps<"button"> & { variant?: Variant }) {
  return (
    <button
      {...props}
      type={type}
      className={classes("ui-button", variant, className)}
    />
  );
}
