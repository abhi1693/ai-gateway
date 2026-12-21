"use client";

import { Dialog } from "@/ui/organisms/dialog";
import { Button } from "@/ui/atoms";
import { useId, useState, type ReactNode } from "react";
import { Trash2 } from "lucide-react";
export function Confirm({
  label,
  title,
  children,
  action,
  busy,
  icon = <Trash2 />,
  compact = false,
  danger = true,
  dismiss = "Cancel",
}: {
  label: string;
  title: string;
  children: ReactNode;
  action: () => Promise<string | undefined>;
  busy: boolean;
  icon?: ReactNode;
  compact?: boolean;
  danger?: boolean;
  dismiss?: string;
}) {
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);
  const id = useId();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  return (
    <>
      <Button
        type="button"
        variant={danger ? "danger" : "secondary"}
        className={compact ? "square" : undefined}
        aria-haspopup="dialog"
        disabled={busy}
        aria-label={title}
        title={title}
        onClick={() => {
          setError("");
          setOpen(true);
        }}
      >
        {icon}
        {!compact && label}
      </Button>
      {open && (
        <Dialog title={title} busy={pending} onDismiss={close} describedBy={id}>
          <p id={id}>{children}</p>
          <div role="alert">{error}</div>
          <div className="actions">
            <Button type="button" disabled={pending} onClick={close}>
              {dismiss}
            </Button>
            <Button
              type="button"
              variant={danger ? "destructive" : "primary"}
              disabled={busy || pending}
              aria-busy={pending}
              onClick={async () => {
                setPending(true);
                try {
                  const message = await action();
                  if (message) setError(message);
                  else close();
                } catch {
                  setError("The request failed. Please try again.");
                } finally {
                  setPending(false);
                }
              }}
            >
              {pending ? "Working…" : label}
            </Button>
          </div>
        </Dialog>
      )}
    </>
  );
}
