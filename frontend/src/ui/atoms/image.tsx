import type { ComponentProps } from "react";

export function Image(props: ComponentProps<"img"> & { alt: string }) {
  return <img decoding="async" {...props} />;
}
