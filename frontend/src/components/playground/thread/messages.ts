import type { ThreadMessageLike } from "@assistant-ui/react";
import type { ReactNode } from "react";
import type { Line } from "@/components/playground/model";

export function convertMessage(m: Line): ThreadMessageLike {
  return {
    id: m.id,
    role: m.role === "developer" ? "system" : m.role,
    content: m.citedText ?? m.text,
  };
}

export type Actions = {
  jobId?: string;
  edit?: (m: Line) => void;
  retry?: () => void;
  repeat?: () => void;
  editImage?: (file: NonNullable<Line["files"]>[number]) => void;
};

export type PromptProps = {
  draft: string;
  onDraft: (s: string) => void;
  canSend: boolean;
  busy: boolean;
  stop?: () => void;
  submit: () => void;
  controls: ReactNode;
  before: ReactNode;
  placeholder: string;
  rawMode: boolean;
};
