import type { ReactNode } from "react";

export function Badge({
  children,
  muted,
}: Readonly<{
  children: ReactNode;
  muted?: boolean;
}>) {
  return <span className={muted ? "pill off" : "pill"}>{children}</span>;
}
