"use client";

import { useRef } from "react";
import type { LucideIcon } from "lucide-react";
import { Button, Icon, Input } from "../atoms";
import { IconButton } from "../molecules";

export function FilePicker({
  label,
  action,
  icon,
  compact = false,
  accept,
  multiple,
  disabled,
  onPick,
}: Readonly<{
  label: string;
  action: string;
  icon: LucideIcon;
  compact?: boolean;
  accept: string;
  multiple?: boolean;
  disabled?: boolean;
  onPick: (files: File[]) => void;
}>) {
  const input = useRef<HTMLInputElement>(null);
  const open = () => input.current?.click();
  return (
    <>
      <Input
        hidden
        type="file"
        ref={input}
        aria-label={label}
        accept={accept}
        multiple={multiple}
        disabled={disabled}
        onChange={(event) => {
          const files = Array.from(event.currentTarget.files ?? []);
          // The next selection may be the same file, including after a failed upload.
          event.currentTarget.value = "";
          if (files.length) onPick(files);
        }}
      />
      {compact ? (
        <IconButton
          variant="quiet"
          icon={icon}
          label={action}
          disabled={disabled}
          onClick={open}
        />
      ) : (
        <Button disabled={disabled} onClick={open}>
          <Icon icon={icon} />
          {action}
        </Button>
      )}
    </>
  );
}
