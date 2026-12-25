"use client";
import { ErrorToast } from "@/ui/organisms/notifications";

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
  const renderResult = (result: Exclude<typeof state.result, string>) => {
    if (result) {
      const unit = result.models === 1 ? " model" : " models";
      return (
        <>
          <CheckCircle2 />
          Connected ·{" "}
          {result.models === 0
            ? "No models returned"
            : result.models.toLocaleString() + unit}{" "}
          · {result.duration_ms.toLocaleString()} ms
        </>
      );
    }
    return pending
      ? "Requesting models…"
      : "Lists models without saving or sending a prompt.";
  };
  return (
    <div className="connection-check">
      <Button type="button" onClick={onCheck} disabled={disabled || pending}>
        <Plug />
        {pending ? "Testing…" : "Test connection"}
      </Button>
      {typeof result === "string" ? (
        <ErrorToast message={result} />
      ) : (
        <output data-verified={!!result} className="status-block">
          {renderResult(result)}
        </output>
      )}
    </div>
  );
}
