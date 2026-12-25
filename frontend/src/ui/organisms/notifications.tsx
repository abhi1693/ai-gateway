"use client";

import { useEffect } from "react";
import { Toaster, toast } from "sonner";
import { confirmationKey, notifyError } from "../feedback";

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

export function Notifications({ id }: Readonly<{ id?: string }>) {
  useEffect(() => {
    if (id) return;
    try {
      const raw = sessionStorage.getItem(confirmationKey);
      if (!raw) return;
      sessionStorage.removeItem(confirmationKey);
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
