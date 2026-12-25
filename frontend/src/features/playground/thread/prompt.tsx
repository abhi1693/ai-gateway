"use client";

import { ComposerPrimitive, useAui } from "@assistant-ui/react";
import { ArrowUp, Square } from "lucide-react";
import { useLayoutEffect, useRef } from "react";
import { IconButton } from "@/ui/molecules";
import type { PromptProps } from "./messages";

export function Prompt({
  draft,
  onDraft,
  canSend,
  busy,
  submit,
  stop,
  controls,
  before,
  placeholder,
  rawMode,
}: Readonly<PromptProps>) {
  const aui = useAui();
  const input = useRef<HTMLTextAreaElement>(null);
  const generating = !!stop;
  const shown = generating ? "" : draft;
  const restoreFocus = useRef(false);
  useLayoutEffect(() => {
    if (aui.composer().getState().text !== shown) aui.composer().setText(shown);
    if (generating) restoreFocus.current = true;
    if (!busy && restoreFocus.current) {
      restoreFocus.current = false;
      if (
        document.activeElement === document.body &&
        matchMedia("(pointer:fine)").matches
      )
        input.current?.focus({ preventScroll: true });
    }
  }, [aui, shown, generating, busy]);
  return (
    <div className="pg-composer">
      {before}
      <div className="pg-compose-box">
        {!rawMode && (
          <ComposerPrimitive.Input
            className="pg-input"
            ref={input}
            minRows={1}
            maxRows={7}
            aria-label="Prompt"
            placeholder={generating ? "Waiting for the response…" : placeholder}
            disabled={busy}
            autoComplete="off"
            submitMode="none"
            addAttachmentOnPaste={false}
            onChange={(e) => onDraft(e.currentTarget.value)}
            onKeyDown={(e) => {
              if (
                e.key !== "Enter" ||
                e.shiftKey ||
                e.nativeEvent.isComposing ||
                e.keyCode === 229
              )
                return;
              if (
                !e.ctrlKey &&
                !e.metaKey &&
                matchMedia("(pointer: coarse) and (not (any-pointer: fine))")
                  .matches
              )
                return;
              e.preventDefault();
              if (canSend) submit();
            }}
          />
        )}
        <div className="pg-compose-controls">
          {controls}
          {generating ? (
            <IconButton
              className="pg-send"
              variant="primary"
              label="Stop generating"
              icon={Square}
              onClick={stop}
            />
          ) : (
            <IconButton
              className="pg-send"
              variant="primary"
              label="Send message"
              icon={ArrowUp}
              disabled={!canSend}
              onClick={submit}
            />
          )}
        </div>
      </div>
    </div>
  );
}
