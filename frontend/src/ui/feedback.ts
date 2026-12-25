import { toast } from "sonner";
import { navigationTarget } from "@/lib/navigation";

export const confirmationKey = "gateway:confirmation";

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

// A successful action can start a full document navigation before it returns.
// Only carry short UI confirmations across pages, never API responses or errors.
export function confirmed(message: string, toasterId?: string) {
  if (!message) return;
  const path = navigationTarget();
  if (path) {
    try {
      sessionStorage.setItem(
        confirmationKey,
        JSON.stringify({ path, message, expires: Date.now() + 15000 }),
      );
      return;
    } catch {
      // Restricted browser storage must not turn a successful save into an error.
    }
  }
  toast.success(message, { id: message, toasterId });
}
