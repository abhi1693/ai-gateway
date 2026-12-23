"use client";
import { ErrorToast } from "@/components/notifications";

export function Warning({ error }: { error: unknown }) {
  if (!error) return null;
  return (
    <ErrorToast
      message={
        error instanceof Error
          ? error.message
          : "Couldn’t refresh costs. Try again."
      }
    />
  );
}
