"use client";

import { useCopy } from "./use-copy";
import { Copy, Check } from "lucide-react";
import { IconButton } from "@/ui/atoms";

export function CopyButton({
  value,
  label = "Copy message",
}: {
  value: string | (() => string);
  label?: string;
}) {
  const { copy, copied } = useCopy(2200);
  return (
    <span className="copy-action">
      <IconButton
        icon={copied ? Check : Copy}
        label={label}
        variant="quiet"
        onClick={() => copy(typeof value === "function" ? value() : value)}
      />
      {copied !== undefined && (
        <small role="status">{copied ? "Copied" : "Copy failed"}</small>
      )}
    </span>
  );
}
