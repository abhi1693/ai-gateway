"use client";

import { useId, type ReactNode } from "react";
import { Label } from "@/ui/atoms";

export function Field({
  label,
  hint,
  error,
  children,
  className,
}: Readonly<{
  label: string;
  hint?: ReactNode;
  error?: string;
  className?: string;
  children: (props: {
    id: string;
    "aria-describedby"?: string;
    "aria-invalid"?: boolean;
  }) => ReactNode;
}>) {
  const id = useId();
  return (
    <div className={"field " + (className ?? "")}>
      <Label htmlFor={id}>{label}</Label>
      {children({
        id,
        "aria-describedby": error || hint ? id + "-help" : undefined,
        "aria-invalid": error ? true : undefined,
      })}
      <small role={error ? "alert" : undefined} id={id + "-help"}>
        {error || hint}
      </small>
    </div>
  );
}
