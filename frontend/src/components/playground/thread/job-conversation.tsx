"use client";

import {
  AssistantRuntimeProvider,
  ThreadPrimitive,
  useExternalStoreRuntime,
} from "@assistant-ui/react";
import { useMemo } from "react";
import type { Line } from "@/components/playground/model";
import { convertMessage } from "./messages";
import { Bubble } from "./bubble";

export function JobConversation({
  lines,
  jobId,
}: Readonly<{
  lines: Line[];
  jobId: string;
}>) {
  const runtime = useExternalStoreRuntime<Line>({
    messages: lines,
    convertMessage,
    isDisabled: true,
    onNew: async () => {},
  });
  const lookup = useMemo(() => new Map(lines.map((m) => [m.id, m])), [lines]);
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadPrimitive.Root className="pg-readonly" aria-label="Conversation">
        <ThreadPrimitive.Messages>
          {({ message }) => {
            const item = lookup.get(message.id);
            return item ? <Bubble item={item} actions={{ jobId }} /> : null;
          }}
        </ThreadPrimitive.Messages>
      </ThreadPrimitive.Root>
    </AssistantRuntimeProvider>
  );
}
