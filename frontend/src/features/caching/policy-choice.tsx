import { Segments } from "@/ui/molecules/segments";

export function PolicyChoice<T extends string>({
  label,
  caption,
  choices,
  value,
  change,
  hint,
}: Readonly<{
  label: string;
  caption?: string;
  choices: Record<T, string>;
  value: T;
  change: (value: T) => void;
  hint: string;
}>) {
  return (
    <div className="cache-choice">
      <strong>{caption ?? label}</strong>
      <Segments
        label={label}
        options={choices}
        selected={value}
        onChange={change}
      />
      <small>{hint}</small>
    </div>
  );
}
