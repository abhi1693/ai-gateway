"use client";

import {
  AssistantRuntimeProvider,
  ThreadPrimitive,
  useExternalStoreRuntime,
} from "@assistant-ui/react";
import { ArrowDown } from "lucide-react";
import { useMemo, type ReactNode } from "react";
import { Icon } from "@/ui/atoms";
import type { Line } from "@/features/playground/model";
import { convertMessage, type Actions, type PromptProps } from "./messages";
import { Bubble } from "./bubble";
import { Prompt } from "./prompt";

export function Thread({
  lines,
  empty,
  footer,
  actions,
  working,
  ...prompt
}: PromptProps & {
  lines: Line[];
  empty: ReactNode;
  footer: ReactNode;
  actions: Actions;
  working: string;
}) {
  const runtime = useExternalStoreRuntime<Line>({
    messages: lines,
    convertMessage,
    isRunning: !!prompt.stop,
    onNew: () => {
      if (prompt.canSend) prompt.submit();
      return Promise.resolve();
    },
    onCancel: () => Promise.resolve(prompt.stop?.()),
  });
  const lookup = useMemo(() => new Map(lines.map((m) => [m.id, m])), [lines]);
  const last = lines.at(-1);
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadPrimitive.Root
        className={"pg-thread" + (empty ? " pg-start" : "")}
      >
        <ThreadPrimitive.Viewport
          className="pg-viewport"
          autoScroll={lines.length > 0}
          aria-label="Conversation"
        >
          <div className="pg-transcript">
            {!lines.length && empty}
            <ThreadPrimitive.Messages>
              {({ message }) => {
                const item = lookup.get(message.id);
                if (!item) return null;
                const answer = last === item && item.role === "assistant";
                return (
                  <Bubble
                    item={item}
                    writing={
                      !!prompt.stop &&
                      last === item &&
                      item.role === "assistant"
                    }
                    actions={
                      prompt.busy
                        ? {}
                        : {
                            ...actions,
                            retry: answer ? actions.retry : undefined,
                            repeat: answer ? actions.repeat : undefined,
                          }
                    }
                  />
                );
              }}
            </ThreadPrimitive.Messages>
            {working && (
              <output className="pg-working">
                <span aria-hidden="true" />
                {working}
              </output>
            )}
            {footer}
          </div>
        </ThreadPrimitive.Viewport>
        <div className="pg-bottom">
          {lines.length > 0 && (
            <ThreadPrimitive.ScrollToBottom
              className="pg-scroll"
              aria-label="Go to latest message"
            >
              <Icon icon={ArrowDown} />
            </ThreadPrimitive.ScrollToBottom>
          )}
          <Prompt {...prompt} />
        </div>
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  );
}
