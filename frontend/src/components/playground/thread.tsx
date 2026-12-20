"use client";

import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  useAui,
  useExternalStoreRuntime,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import { MarkdownTextPrimitive } from "@assistant-ui/react-markdown";
import remarkGfm from "remark-gfm";
import {
  ArrowDown,
  ArrowUp,
  FileText,
  Pencil,
  RotateCcw,
  Square,
  Waypoints,
} from "lucide-react";
import { useLayoutEffect, useMemo, useRef, type ReactNode } from "react";
import { Button, Icon, IconButton, Link } from "@/ui/atoms";
import { CopyButton } from "@/ui/molecules/fields";
import { Files } from "../media/result";
import { type Line } from "./model";

function Markdown() {
  return (
    <MarkdownTextPrimitive
      className="pg-markdown"
      smooth={false}
      defer
      skipHtml
      remarkPlugins={[remarkGfm]}
      components={{
        // Model output is untrusted. Never issue automatic network requests.
        img: ({ alt }) => <span>{alt || "External image"}</span>,
        a: ({ children, href }) =>
          href && /^https?:\/\/[^\s]/i.test(href) ? (
            <Link
              href={href}
              target="_blank"
              rel="noopener noreferrer nofollow"
            >
              {children}
            </Link>
          ) : (
            <span>{children}</span>
          ),
        table: ({ children }) => (
          <div className="pg-table">
            <table>{children}</table>
          </div>
        ),
        CodeHeader: ({ language, code }) => (
          <div className="pg-code-title">
            <span>{language || "Code"}</span>
            <CopyButton label="Copy code" value={code} />
          </div>
        ),
      }}
    />
  );
}

const parts = { Text: Markdown };
function convertMessage(m: Line): ThreadMessageLike {
  return {
    id: m.id,
    role: m.role === "developer" ? "system" : m.role,
    content: m.text,
  };
}

type Actions = {
  jobId?: string;
  edit?: (m: Line) => void;
  retry?: () => void;
  editImage?: (file: NonNullable<Line["files"]>[number]) => void;
};
function Bubble({
  item,
  actions,
  writing = false,
}: {
  item: Line;
  actions: Actions;
  writing?: boolean;
}) {
  const assistant = item.role === "assistant";
  const user = item.role === "user";
  return (
    <MessagePrimitive.Root
      className={"pg-message pg-" + item.role}
      data-role={item.role}
    >
      {!user && (
        <div className="pg-speaker">
          {assistant && (
            <span className="pg-avatar">
              <Icon icon={Waypoints} />
            </span>
          )}
          {assistant
            ? item.model || "Assistant"
            : item.role === "developer"
              ? "Developer"
              : "System"}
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
          {actions.retry && (
            <Button variant="quiet" onClick={actions.retry}>
              <Icon icon={RotateCcw} />
              Regenerate
            </Button>
          )}
        </div>
      )}
    </MessagePrimitive.Root>
  );
}

export function JobConversation({
  lines,
  jobId,
}: {
  lines: Line[];
  jobId: string;
}) {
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

type PromptProps = {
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
function Prompt({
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
}: PromptProps) {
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
    onNew: async () => {
      if (prompt.canSend) prompt.submit();
    },
    onCancel: async () => prompt.stop?.(),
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
                            retry:
                              last === item && item.role === "assistant"
                                ? actions.retry
                                : undefined,
                          }
                    }
                  />
                );
              }}
            </ThreadPrimitive.Messages>
            {working && (
              <div className="pg-working" role="status">
                <span aria-hidden="true" />
                {working}
              </div>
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
