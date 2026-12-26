"use client";

import { useRef } from "react";
import { Textarea } from "@/ui/atoms";
import { useCopy } from "./use-copy";
import { Copy, Check } from "lucide-react";
import { IconButton } from "@/ui/molecules";

export function CopyButton({
  value,
  label = "Copy message",
}: Readonly<{
  value: string | (() => string);
  label?: string;
}>) {
  const manual = useRef<HTMLTextAreaElement>(null);
  const { copy, copied } = useCopy(2200);
  return (
    <span className="copy-action">
      <IconButton
        icon={copied ? Check : Copy}
        label={label}
        variant="quiet"
        onClick={() =>
          copy(typeof value === "function" ? value() : value, manual.current)
        }
      />
      <Textarea
        ref={manual}
        popover="auto"
        readOnly
        aria-label="Text to copy"
        rows={6}
        onToggle={({ currentTarget }) => {
          if (!currentTarget.matches(":popover-open")) currentTarget.value = "";
        }}
      />
    </span>
  );
}
