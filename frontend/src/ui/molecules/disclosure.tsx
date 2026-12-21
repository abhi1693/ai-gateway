import type { ComponentProps, ReactNode } from "react";

export function Disclosure({
  summary,
  children,
  ...props
}: ComponentProps<"details"> & { summary: ReactNode }) {
  return (
    <details {...props}>
      <summary>{summary}</summary>
      {children}
    </details>
  );
}
