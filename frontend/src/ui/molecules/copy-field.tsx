"use client";

import { useCopy } from "./use-copy";
import { useRef, type ReactNode } from "react";
import { Copy, Check } from "lucide-react";
import { Button, Icon, Input, Label, Textarea } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";

export function CopyField({
  label,
  value,
  children,
  autoFocus = false,
  multiline = false,
  inline = false,
}: Readonly<{
  label: string;
  value: string;
  children?: ReactNode;
  autoFocus?: boolean;
  multiline?: boolean;
  inline?: boolean;
}>) {
  const input = useRef<HTMLInputElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const code = useRef<HTMLElement>(null);
  const { copy, copied } = useCopy(3000);
  const copyValue = () =>
    copy(value, code.current ?? textarea.current ?? input.current);
  if (inline)
    return (
      <div className="copy-line">
        <code ref={code}>{value}</code>
        <IconButton
          variant="quiet"
          icon={copied ? Check : Copy}
          label={"Copy " + label}
          onClick={copyValue}
        />
      </div>
    );
  return (
    <div>
      <div className={multiline ? "secret multiline" : "secret"}>
        <Label>
          {label}
          {multiline ? (
            <Textarea
              ref={textarea}
              readOnly
              value={value}
              rows={12}
              spellCheck={false}
            />
          ) : (
            <Input
              ref={input}
              autoFocus={autoFocus}
              readOnly
              value={value}
              onFocus={(e) => e.target.select()}
            />
          )}
        </Label>
        <Button type="button" onClick={copyValue}>
          <Icon icon={copied ? Check : Copy} />
          Copy
        </Button>
        {children}
      </div>
    </div>
  );
}
