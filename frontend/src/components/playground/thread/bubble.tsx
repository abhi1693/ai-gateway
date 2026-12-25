"use client";

import { MessagePrimitive } from "@assistant-ui/react";
import { FileText, Pencil, Repeat2, RotateCcw } from "lucide-react";
import { BrandMark } from "@/components/brand";
import { Button, Icon } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";
import { CopyButton } from "@/ui/molecules/fields";
import { Files } from "@/components/media/files";
import type { Line } from "@/components/playground/model";
import { Markdown } from "./markdown";
import type { Actions } from "./messages";

const parts = { Text: Markdown };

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
        <div className="pg-parts">
          {item.attachments.map((name, i) => (
            <span key={i}>
              <Icon icon={FileText} />
              {name}
            </span>
          ))}
        </div>
      )}
      {!!item.parts?.length && (
        <div className="pg-parts">
          {item.parts.map((part, i) => (
            <span key={i}>
              <Icon icon={FileText} />
              {part.file?.filename || part.type}
            </span>
          ))}
        </div>
      )}
      {assistant ? (
        <MessagePrimitive.Parts components={parts} />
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
