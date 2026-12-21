import { useEffect, useState } from "react";

// On non-TLS LAN deployments, copy the visible selection when possible.
// Keep it selected on failure so the user can still copy it manually.
function copySelection(text: string, target?: HTMLElement | null) {
  const focused = document.activeElement;
  const field = target ?? document.createElement("textarea");
  if (!target && field instanceof HTMLTextAreaElement) {
    field.value = text;
    field.readOnly = true;
    field.style.position = "fixed";
    field.style.opacity = "0";
    (focused?.closest("dialog") ?? document.body).append(field);
  }
  try {
    const selection = window.getSelection();
    if (
      field instanceof HTMLInputElement ||
      field instanceof HTMLTextAreaElement
    ) {
      field.focus({ preventScroll: true });
      field.select();
      if (document.activeElement !== field) return false;
    } else {
      const range = document.createRange();
      range.selectNodeContents(field);
      selection?.removeAllRanges();
      selection?.addRange(range);
      if (selection?.toString() !== text) return false;
    }
    const copied = document.execCommand("copy");
    if (copied && field.tagName === "CODE") selection?.removeAllRanges();
    return copied;
  } finally {
    if (!target) {
      field.remove();
      if (focused instanceof HTMLElement)
        focused.focus({ preventScroll: true });
    }
  }
}

export function useCopy(timeout?: number) {
  const [copied, setCopied] = useState<boolean>();
  useEffect(() => {
    if (!timeout || copied === undefined) return;
    const timer = setTimeout(() => setCopied(undefined), timeout);
    return () => clearTimeout(timer);
  }, [copied, timeout]);

  async function copy(text: string, target?: HTMLElement | null) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
    } catch {
      try {
        setCopied(copySelection(text, target));
      } catch {
        setCopied(false);
      }
    }
  }
  return { copy, copied };
}
