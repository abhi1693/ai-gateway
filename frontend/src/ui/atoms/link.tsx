import type { ComponentProps } from "react";
import { scopedHref } from "@/lib/navigation";
import { type Variant, classes } from "./button-styles";

export function Link({
  variant,
  className,
  ...props
}: ComponentProps<"a"> & { variant?: Variant }) {
  return (
    <a
      {...props}
      href={props.href && scopedHref(props.href)}
      className={classes(variant && "button", variant, className)}
    />
  );
}
