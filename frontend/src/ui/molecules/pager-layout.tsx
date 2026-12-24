import type { ReactNode } from "react";

export function PagerLayout({
  summary,
  children,
}: Readonly<{
  summary: ReactNode;
  children: ReactNode;
}>) {
  return (
    <div className="pager">
      <span>{summary}</span>
      {children}
    </div>
  );
}
