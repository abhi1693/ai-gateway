"use client";

import { Button } from "../atoms";

export function Segments<T extends string>({
  label,
  options,
  counts,
  selected,
  onChange,
  variant = "group",
}: Readonly<{
  label: string;
  options: Partial<Record<T, string>>;
  counts?: Partial<Record<T, number>>;
  selected: T;
  onChange: (v: T) => void;
  variant?: "group" | "tabs";
}>) {
  const tabs = variant === "tabs";
  const Container = tabs ? "nav" : "div";
  return (
    <Container
      role={tabs ? undefined : "group"}
      aria-label={label}
      className={tabs ? "section-tabs" : "segments"}
    >
      {(Object.keys(options) as T[]).map((key) => (
        <Button
          key={key}
          type="button"
          variant={tabs ? "quiet" : "secondary"}
          aria-pressed={key === selected}
          aria-description={
            counts?.[key] ? counts[key] + " configured" : undefined
          }
          onClick={() => onChange(key)}
        >
          {options[key]}
          {!!counts?.[key] && (
            <span className="segment-count" aria-hidden>
              {counts[key]}
            </span>
          )}
        </Button>
      ))}
    </Container>
  );
}
