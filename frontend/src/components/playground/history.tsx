import { useEffect, useRef, useState } from "react";
import {
  Check,
  ChevronLeft,
  ChevronRight,
  History as HistoryIcon,
  MessageSquare,
  Pencil,
  X,
} from "lucide-react";
import { Button, Icon, IconButton, Input, Link } from "@/ui/atoms";
import { Confirm } from "@/ui/organisms/confirm";
import { replacePage } from "@/lib/navigation";
import {
  useDeletePlaygroundChat,
  useListPlaygroundChats,
  useRenamePlaygroundChat,
  type ChatDetail,
  type ChatSummary,
  getListPlaygroundChatsQueryKey,
} from "@/lib/api/generated";
import { date } from "../monitoring/shared";
import type { Context } from "../workspace";
import { chatURL } from "./model";

const limit = 40;
export function History({
  ctx,
  current,
  onRename,
  busy,
}: {
  ctx: Context;
  current?: string;
  onRename: (title: string) => void;
  busy: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  const [offset, page] = useState(0);
  const [editing, edit] = useState<ChatSummary>();
  const [error, report] = useState("");
  const params = { offset, limit };
  const chats = useListPlaygroundChats(params, {
    query: {
      queryKey: [...getListPlaygroundChatsQueryKey(params), ctx.data.owner],
      enabled: open,
      staleTime: 0,
    },
  });
  const rename = useRenamePlaygroundChat({ request: ctx.options });
  const remove = useDeletePlaygroundChat({ request: ctx.options });
  const waiting = rename.isPending || remove.isPending;
  useEffect(() => {
    if (open) ref.current?.showModal();
  }, [open]);
  async function save() {
    const title = editing?.title.trim();
    if (!editing || waiting || !title) return;
    report("");
    try {
      await rename.mutateAsync({ chatId: editing.id, data: { title } });
      if (editing.id === current) onRename(title);
      edit(undefined);
      await chats.refetch();
    } catch (e) {
      report((e as Error).message);
    }
  }
  return (
    <>
      <Button
        variant="quiet"
        disabled={busy}
        className="pg-history-trigger"
        aria-label="Chat history"
        title="Chat history"
        onClick={() => {
          page(0);
          edit(undefined);
          report("");
          setOpen(true);
        }}
      >
        <Icon icon={HistoryIcon} />
        <span>History</span>
      </Button>
      <dialog
        ref={ref}
        className="pg-history"
        aria-labelledby="pg-history-heading"
        onClose={() => setOpen(false)}
      >
        <div className="dialog-heading">
          <h2 id="pg-history-heading">Chat history</h2>
          <IconButton
            icon={X}
            variant="quiet"
            label="Close history"
            onClick={() => ref.current?.close()}
          />
        </div>
        <small>Conversations are saved in this workspace until deleted.</small>
        {error && <p role="alert">{error}</p>}
        {chats.isLoading && <p role="status">Loading conversations…</p>}
        {chats.isError && (
          <p role="alert">{(chats.error as unknown as Error).message}</p>
        )}
        {chats.data && !chats.data.items.length && (
          <p>No saved conversations yet.</p>
        )}
        <div className="pg-chats">
          {chats.data?.items.map((chat) =>
            editing?.id === chat.id ? (
              <form
                className="pg-chat-row"
                key={chat.id}
                onSubmit={(e) => {
                  e.preventDefault();
                  void save();
                }}
              >
                <Input
                  autoFocus
                  aria-label="Chat name"
                  maxLength={120}
                  value={editing.title}
                  onChange={(e) => edit({ ...chat, title: e.target.value })}
                />
                <IconButton
                  type="submit"
                  label="Save chat name"
                  icon={Check}
                  variant="primary"
                  disabled={waiting || !editing.title.trim()}
                />
                <IconButton
                  label="Cancel rename"
                  icon={X}
                  variant="quiet"
                  disabled={waiting}
                  onClick={() => {
                    edit(undefined);
                    report("");
                  }}
                />
              </form>
            ) : (
              <div
                className="pg-chat-row"
                key={chat.id}
                data-current={current === chat.id}
              >
                <Link
                  href={chatURL(chat.id)}
                  aria-current={current === chat.id ? "page" : undefined}
                >
                  <Icon icon={MessageSquare} />
                  <span>
                    <strong>{chat.title}</strong>
                    <small>
                      {date(chat.updated)} · {chat.turns}{" "}
                      {chat.turns === 1 ? "turn" : "turns"}
                    </small>
                  </span>
                </Link>
                <IconButton
                  icon={Pencil}
                  label={"Rename " + chat.title}
                  variant="quiet"
                  disabled={waiting}
                  onClick={() => {
                    report("");
                    edit(chat);
                  }}
                />
                <Confirm
                  title={"Delete " + chat.title + "?"}
                  label="Delete chat"
                  compact
                  busy={waiting}
                  action={async () => {
                    try {
                      await remove.mutateAsync({ chatId: chat.id });
                      if (chat.id === current) {
                        replacePage("/playground");
                        return;
                      }
                      if (offset && chats.data?.items.length === 1)
                        page(offset - limit);
                      else await chats.refetch();
                    } catch (e) {
                      return (e as Error).message;
                    }
                  }}
                >
                  This permanently removes the chat, all its turns and attached
                  files from your workspace. Usage records remain in Logs.
                </Confirm>
              </div>
            ),
          )}
        </div>
        {(!!offset || chats.data?.more) && (
          <div className="pg-pages">
            <Button
              disabled={waiting || !offset}
              onClick={() => page(offset - limit)}
            >
              Newer
            </Button>
            <Button
              disabled={waiting || !chats.data?.more}
              onClick={() => page(offset + limit)}
            >
              Older
            </Button>
          </div>
        )}
      </dialog>
    </>
  );
}

export function Turns({ value }: { value: ChatDetail }) {
  const { chat, number } = value;
  if (chat.turns === 1) return null;
  return (
    <nav aria-label="Saved turns" className="pg-turns">
      {number > 1 && (
        <Link
          variant="quiet"
          className="square"
          aria-label="Previous turn"
          href={chatURL(chat.id, number - 1)}
        >
          <Icon icon={ChevronLeft} />
        </Link>
      )}
      <span>
        Turn {number} of {chat.turns}
      </span>
      {number < chat.turns && (
        <Link
          variant="quiet"
          className="square"
          aria-label="Next turn"
          href={chatURL(chat.id, number + 1)}
        >
          <Icon icon={ChevronRight} />
        </Link>
      )}
    </nav>
  );
}
