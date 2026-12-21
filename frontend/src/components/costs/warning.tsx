"use client";

export function Warning({ error }: { error: unknown }) {
  if (!error) return null;
  return (
    <p role="alert" className="monitor-alert">
      {error instanceof Error
        ? error.message
        : "Couldn’t refresh costs. Try again."}
    </p>
  );
}
