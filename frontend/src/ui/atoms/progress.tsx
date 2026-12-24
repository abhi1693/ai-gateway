export function Progress({
  label,
  value,
  valueText,
  tone,
}: Readonly<{
  label: string;
  value: number;
  valueText?: string;
  tone?: "normal" | "warning" | "high" | "limit";
}>) {
  return (
    <progress
      aria-label={label}
      max={100}
      value={Math.max(0, Math.min(100, value))}
      className="ui-progress"
      aria-valuetext={valueText}
      data-tone={tone ?? (value <= 10 ? "warning" : "normal")}
    />
  );
}
