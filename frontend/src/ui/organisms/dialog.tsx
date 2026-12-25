"use client";
import { Notifications } from "@/ui/organisms/notifications";

import {
  useId,
  useLayoutEffect,
  useRef,
  type ReactNode,
  type RefObject,
} from "react";
import { X } from "lucide-react";
import { IconButton } from "../molecules";

type DialogProps = {
  children: ReactNode;
  className?: string;
  onDismiss: () => void;
  busy?: boolean;
  describedBy?: string;
  toasterId?: string;
  dialogRef?: RefObject<HTMLDialogElement | null>;
} & (
  | { title: string; closeLabel?: string; label?: never }
  | { label: string; title?: never; closeLabel?: never }
);

/** Mount while open. Drawers with their own header supply a label instead of a title. */
export function Dialog({
  title,
  label,
  children,
  className,
  onDismiss,
  closeLabel = "Close",
  busy = false,
  describedBy,
  toasterId,
  dialogRef,
}: DialogProps) {
  const id = useId();
  const local = useRef<HTMLDialogElement>(null);
  const ref = dialogRef ?? local;
  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    // Close before unmount so the browser restores focus to the opener.
    return () => dialog.close();
  }, [ref]);

  return (
    <dialog
      ref={ref}
      data-toaster={toasterId ?? id}
      className={className}
      aria-label={label}
      aria-labelledby={title ? id : undefined}
      aria-describedby={describedBy}
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onDismiss();
      }}
    >
      {title && (
        <header className="dialog-heading">
          <h2 id={id}>{title}</h2>
          <IconButton
            variant="quiet"
            label={closeLabel}
            icon={X}
            disabled={busy}
            onClick={onDismiss}
          />
        </header>
      )}
      <Notifications id={toasterId ?? id} />
      {children}
    </dialog>
  );
}
