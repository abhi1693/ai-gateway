"use client";

import { useEffect } from "react";
import { Toaster, toast } from "sonner";
import { navigationTarget } from "@/lib/navigation";

// A modal makes the page toaster inert. Target the innermost open dialog.
export function activeToaster() {
  const dialog = Array.from(
    document.querySelectorAll<HTMLDialogElement>("dialog:modal[data-toaster]"),
  ).at(-1);
  return dialog?.dataset.toaster;
}

export function notifyError(message: string) {
  if (!message) return;
  const toasterId = activeToaster();
  return toast.error(message, {
    id: JSON.stringify(["error", toasterId, message]),
    toasterId,
    duration: 6500,
  });
}

// A failed polling query may re-render many times before it recovers.
export function ErrorToast({ message }: { message: string }) {
  useEffect(() => {
    const id = notifyError(message);
    return () => {
      if (id !== undefined) toast.dismiss(id);
    };
  }, [message]);
  return null;
}

const key = "gateway:confirmation";

// A successful action can start a full document navigation before it returns.
// Only carry short UI confirmations across pages, never API responses or errors.
export function confirmed(message: string, toasterId?: string) {
  if (!message) return;
  const path = navigationTarget();
  if (path) {
    try {
      sessionStorage.setItem(
        key,
        JSON.stringify({ path, message, expires: Date.now() + 15000 }),
      );
      return;
    } catch {
      // Restricted browser storage must not turn a successful save into an error.
    }
  }
  toast.success(message, { id: message, toasterId });
}

export function Notifications({ id }: Readonly<{ id?: string }>) {
  useEffect(() => {
    if (id) return;
    try {
      const raw = sessionStorage.getItem(key);
      if (!raw) return;
      sessionStorage.removeItem(key);
      const saved = JSON.parse(raw);
      if (
        saved.path === location.pathname &&
        saved.expires > Date.now() &&
        typeof saved.message === "string"
      ) {
        toast.success(saved.message, { id: saved.message });
      }
    } catch {
      // Storage may be unavailable or left over from an older build.
    }
  }, [id]);
  return (
    <Toaster
      id={id}
      position="bottom-right"
      closeButton
      visibleToasts={3}
      duration={4000}
      offset={24}
      mobileOffset={16}
      toastOptions={{
        className: "gateway-toast",
        closeButtonAriaLabel: "Dismiss notification",
      }}
    />
  );
}
