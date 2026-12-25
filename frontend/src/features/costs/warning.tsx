"use client";
import { ErrorToast } from "@/ui/organisms/notifications";

export function Warning({ error }: Readonly<{ error: unknown }>) {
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
