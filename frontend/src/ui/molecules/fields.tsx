"use client";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
  type ComponentProps,
} from "react";
import { Copy, Search, Check } from "lucide-react";
import { Button, Icon, IconButton, Input, Label, Textarea } from "../atoms";

export function Field({
  label,
  hint,
  error,
  children,
  className,
}: {
  label: string;
  hint?: ReactNode;
  error?: string;
  className?: string;
  children: (props: {
    id: string;
    "aria-describedby"?: string;
    "aria-invalid"?: boolean;
  }) => ReactNode;
}) {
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
export function SearchField({
  label,
  ...props
}: ComponentProps<typeof Input> & { label: string }) {
  return (
    <Label className="lookup">
      <Icon icon={Search} />
      <Input type="search" aria-label={label} placeholder={label} {...props} />
    </Label>
  );
}
export function CopyButton({
  value,
  label = "Copy message",
}: {
  value: string | (() => string);
  label?: string;
}) {
  const [state, show] = useState("");
  useEffect(() => {
    if (!state) return;
    const timer = setTimeout(() => show(""), 2200);
    return () => clearTimeout(timer);
  }, [state]);
  async function copy() {
    const text = typeof value === "function" ? value() : value;
    try {
      await navigator.clipboard.writeText(text);
      show("Copied");
    } catch {
      // Non-TLS LAN deployments have no Clipboard API.
      const field = document.createElement("textarea");
      const focused = document.activeElement;
      field.value = text;
      field.readOnly = true;
      field.style.position = "fixed";
      field.style.opacity = "0";
      (focused?.closest("dialog") ?? document.body).append(field);
      field.select();
      try {
        show(document.execCommand("copy") ? "Copied" : "Copy failed");
      } catch {
        show("Copy failed");
      } finally {
        field.remove();
        if (focused instanceof HTMLElement)
          focused.focus({ preventScroll: true });
      }
    }
  }
  return (
    <span className="copy-action">
      <IconButton
        icon={state === "Copied" ? Check : Copy}
        label={label}
        variant="quiet"
        onClick={copy}
      />
      {state && <small role="status">{state}</small>}
    </span>
  );
}

export function CopyField({
  label,
  value,
  children,
  autoFocus = false,
  multiline = false,
  inline = false,
}: {
  label: string;
  value: string;
  children?: ReactNode;
  autoFocus?: boolean;
  multiline?: boolean;
  inline?: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const code = useRef<HTMLElement>(null);
  const [feedback, setFeedback] = useState("");
  useEffect(() => {
    if (!inline || !feedback) return;
    const id = setTimeout(() => setFeedback(""), 3000);
    return () => clearTimeout(id);
  }, [inline, feedback]);
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setFeedback("Copied.");
      return;
    } catch {}
    const field = multiline ? textarea.current : input.current;
    if (code.current) {
      const range = document.createRange();
      range.selectNodeContents(code.current);
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
    } else if (field) {
      field.focus();
      field.select();
      field.setSelectionRange(0, value.length);
    }
    try {
      const selected = code.current
        ? window.getSelection()?.toString() === value
        : field && document.activeElement === field;
      if (selected && document.execCommand("copy")) {
        if (code.current) window.getSelection()?.removeAllRanges();
        setFeedback("Copied.");
        return;
      }
    } catch {}
    setFeedback(
      "Copy was blocked. Use Ctrl+C, ⌘C or your device’s Copy action.",
    );
  }
  if (inline)
    return (
      <div className="copy-line">
        <code ref={code}>{value}</code>
        <IconButton
          variant="quiet"
          icon={feedback === "Copied." ? Check : Copy}
          label={"Copy " + label}
          onClick={copy}
        />
        <small
          className={feedback === "Copied." ? "sr-only" : undefined}
          aria-live="polite"
        >
          {feedback}
        </small>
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
        <Button type="button" onClick={copy}>
          <Icon icon={Copy} />
          Copy
        </Button>
        {children}
      </div>
      <small aria-live="polite">{feedback}</small>
    </div>
  );
}
