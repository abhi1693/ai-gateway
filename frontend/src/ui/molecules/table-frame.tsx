import type { ReactNode } from "react";

/** Shared by data tables and preformatted Markdown table content. */
export function TableFrame({
  label,
  children,
  footer,
}: Readonly<{
  label: string;
  children: ReactNode;
  footer?: ReactNode;
}>) {
  return (
    <div className="grid-frame">
      <div className="grid-scroll">
        <table aria-label={label}>{children}</table>
      </div>
      {footer}
    </div>
  );
}
