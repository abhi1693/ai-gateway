"use client";

export function Sparkline({ values }: Readonly<{ values: (number | null)[] }>) {
  const maximum = Math.max(...values.map((v) => v ?? 0), 1e-10);
  const points = values
    .map((v, i) =>
      [
        (i * 90) / Math.max(1, values.length - 1),
        29 - (27 * (v ?? 0)) / maximum,
      ].join(","),
    )
    .join(" ");
  return (
    <svg className="spark" viewBox="0 0 90 32" aria-hidden>
      <polyline
        points={points}
        stroke="currentColor"
        fill="none"
        strokeWidth={1.5}
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}
