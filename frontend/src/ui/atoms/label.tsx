import type { ComponentProps } from "react";

export function Label({
  htmlFor,
  children,
  ...props
}: ComponentProps<"label">) {
  return (
    <label {...props} htmlFor={htmlFor}>
      {children}
    </label>
  );
}
