"use client";
import { ErrorToast } from "@/components/notifications";

import { CheckCircle2, Plug } from "lucide-react";
import { Button } from "@/ui/atoms";
import { useConnectionCheck } from "./account-update";

export function ConnectionCheck({
  state,
  disabled,
  onCheck,
}: Readonly<{
  state: ReturnType<typeof useConnectionCheck>;
  disabled: boolean;
  onCheck: () => void;
}>) {
  const { result, pending } = state;
  return (
    <div className="connection-check">
      <Button type="button" onClick={onCheck} disabled={disabled || pending}>
        <Plug />
        {pending ? "Testing…" : "Test connection"}
      </Button>
      {typeof result === "string" ? (
        <ErrorToast message={result} />
      ) : (
        <div role="status" data-verified={!!result}>
          {result ? (
            <>
              <CheckCircle2 />
              Connected ·{" "}
              {result.models === 0
                ? "No models returned"
                : result.models.toLocaleString() +
                  (result.models === 1 ? " model" : " models")}{" "}
              · {result.duration_ms.toLocaleString()} ms
            </>
          ) : pending ? (
            "Requesting models…"
          ) : (
            "Lists models without saving or sending a prompt."
          )}
        </div>
      )}
    </div>
  );
}
