"use client";

import { MessagePrimitive } from "@assistant-ui/react";
import { FileText, Pencil, Repeat2, RotateCcw } from "lucide-react";
import { BrandMark } from "@/ui/molecules/brand";
import { Button, Icon } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";
import { CopyButton } from "@/ui/molecules/fields";
import { Files } from "@/features/media/files";
import type { Line } from "@/features/playground/model";
import { lazy, Suspense } from "react";
import type { Actions } from "./messages";

// Empty conversations have no Markdown. Keep the reply visible as plain text
// while the formatter loads, including on a slow first streaming response.
const parts = {
  Text: lazy(() =>
    import("./markdown").then(({ Markdown }) => ({ default: Markdown })),
  ),
};

function AttachmentNames({ names }: Readonly<{ names: string[] }>) {
  const counts = new Map<string, number>();
  return (
    <div className="pg-parts">
      {names.map((name) => {
        // Names in a saved turn are immutable and can repeat.
        const occurrence = (counts.get(name) ?? 0) + 1;
        counts.set(name, occurrence);
        return (
          <span key={name + ":" + occurrence}>
            <Icon icon={FileText} />
            {name}
          </span>
        );
      })}
    </div>
  );
}

export function Bubble({
  item,
  actions,
  writing = false,
}: Readonly<{
  item: Line;
  actions: Actions;
  writing?: boolean;
}>) {
  const assistant = item.role === "assistant";
  const user = item.role === "user";
  function authorLabel() {
    if (assistant) return item.model || "Assistant";
    return item.role === "developer" ? "Developer" : "System";
  }
  return (
    <MessagePrimitive.Root
      className={"pg-message pg-" + item.role}
      data-role={item.role}
    >
      {!user && (
        <div className="pg-speaker">
          {assistant && <BrandMark className="pg-avatar" />}
          {authorLabel()}
        </div>
      )}
      {!!item.attachments?.length && (
        <AttachmentNames names={item.attachments} />
      )}
      {!!item.parts?.length && (
        <AttachmentNames
          names={item.parts.map((part) => part.file?.filename || part.type)}
        />
      )}
      {assistant ? (
        <Suspense
          fallback={
            <div className="pg-plain">{item.citedText ?? item.text}</div>
          }
        >
          <MessagePrimitive.Parts components={parts} />
        </Suspense>
      ) : (
        <div className="pg-plain">{item.text}</div>
      )}
      {item.files && (
        <Files
          items={item.files}
          jobId={actions.jobId}
          onEdit={actions.editImage}
        />
      )}
      {item.partial && <small>Partial reply · Excluded from follow-ups</small>}
      {!writing && (
        <div className="pg-message-actions">
          {item.text && <CopyButton value={item.text} />}
          {actions.edit && (
            <IconButton
              variant="quiet"
              icon={Pencil}
              label={"Edit " + item.role + " message"}
              onClick={() => actions.edit?.(item)}
            />
          )}
          {actions.repeat && (
            <Button
              variant="quiet"
              onClick={actions.repeat}
              title="Resend this turn with the same input. A cache miss calls the provider."
            >
              <Icon icon={Repeat2} />
              Repeat turn
            </Button>
          )}
          {actions.retry && (
            <Button
              variant="quiet"
              onClick={actions.retry}
              title="Generate a fresh answer and bypass response caching."
            >
              <Icon icon={RotateCcw} />
              Regenerate
            </Button>
          )}
        </div>
      )}
    </MessagePrimitive.Root>
  );
}
