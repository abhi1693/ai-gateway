import type { ComponentProps } from "react";

export function Image({
  alt,
  ...props
}: Readonly<ComponentProps<"img"> & { alt: string }>) {
  return <img alt={alt} decoding="async" {...props} />;
}
