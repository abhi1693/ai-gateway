"use client";

import { Button, IconButton } from "@/ui/atoms";
import { useId, useRef, useState, type ReactNode } from "react";
import { Trash2, X } from "lucide-react";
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
  const dialog = useRef<HTMLDialogElement>(null);
  const id = useId();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  return (
    <>
      <Button
        type="button"
        className={(danger ? "danger " : "") + (compact ? "square" : "")}
        disabled={busy}
        aria-label={title}
        title={title}
        onClick={() => {
          setError("");
          dialog.current?.showModal();
        }}
      >
        {icon}
        {!compact && label}
      </Button>
      <dialog
        onCancel={(e) => {
          if (pending) e.preventDefault();
        }}
        ref={dialog}
        aria-labelledby={id}
        aria-describedby={id + "-desc"}
      >
        <div className="dialog-heading">
          <h2 id={id}>{title}</h2>
          <IconButton
            label="Close"
            disabled={pending}
            icon={X}
            onClick={() => dialog.current?.close()}
          />
        </div>
        <p id={id + "-desc"}>{children}</p>
        <div role="alert">{error}</div>
        <div className="actions">
          <Button
            type="button"
            disabled={pending}
            onClick={() => dialog.current?.close()}
          >
            {dismiss}
          </Button>
          <Button
            type="button"
            className={danger ? "destructive" : "primary"}
            disabled={busy || pending}
            aria-busy={pending}
            onClick={async () => {
              setPending(true);
              try {
                const message = await action();
                if (message) setError(message);
                else dialog.current?.close();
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
      </dialog>
    </>
  );
}
