import { activeToaster, confirmed, notifyError } from "@/ui/feedback";
import { useEffect, useState } from "react";

// Non-TLS origins and denied clipboard permissions require a user copy action.
function selectForCopy(text: string, target: HTMLElement) {
  if (target instanceof HTMLTextAreaElement && target.popover) {
    target.value = text;
    target.showPopover();
  }
  if (
    target instanceof HTMLInputElement ||
    target instanceof HTMLTextAreaElement
  ) {
    target.focus({ preventScroll: true });
    target.select();
    return;
  }
  const range = document.createRange();
  range.selectNodeContents(target);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
}

export function useCopy(timeout: number) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), timeout);
    return () => clearTimeout(timer);
  }, [copied, timeout]);

  async function copy(text: string, target: HTMLElement | null) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      setCopied(false);
      if (target?.isConnected) selectForCopy(text, target);
      notifyError(
        "Copy was blocked. Use Ctrl+C, ⌘C or your device’s Copy action.",
      );
      return;
    }
    setCopied(true);
    confirmed("Copied.", activeToaster());
  }
  return { copy, copied };
}
