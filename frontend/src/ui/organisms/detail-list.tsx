import type { ReactNode } from "react";

export type DetailItem = [label: string, value: ReactNode];

export function DetailList({
  items,
  className = "detail-list",
  omitEmpty = false,
  fallback,
}: Readonly<{
  items: DetailItem[];
  className?: string;
  omitEmpty?: boolean;
  fallback?: ReactNode;
}>) {
  return (
    <dl className={className}>
      {items.map(([label, value]) =>
        omitEmpty && (value == null || value === "") ? null : (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value ?? fallback}</dd>
          </div>
        ),
      )}
    </dl>
  );
}
