import type { ReactNode } from "react";

export function Badge({
  children,
  muted,
}: {
  children: ReactNode;
  muted?: boolean;
}) {
  return <span className={muted ? "pill off" : "pill"}>{children}</span>;
}
