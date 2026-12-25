import { confirmed, notifyError } from "@/ui/feedback";
import { ErrorToast } from "@/ui/organisms/notifications";
import { Dialog } from "@/ui/organisms/dialog";
import { useState } from "react";
import {
  Check,
  History as HistoryIcon,
  MessageSquare,
  Pencil,
  X,
} from "lucide-react";
import { Form, Button, Icon, Input, Link } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";
import { Confirm } from "@/ui/organisms/confirm";
import { replacePage } from "@/lib/navigation";
import {
  useDeletePlaygroundChat,
  useListPlaygroundChats,
  useRenamePlaygroundChat,
  type ChatSummary,
  getListPlaygroundChatsQueryKey,
} from "@/lib/api/generated";
import { date } from "@/components/monitoring/format";
import type { Context } from "@/components/workspace/context";
import { chatURL } from "./model";

const limit = 40;

export function History({
  ctx,
  current,
  onRename,
  busy,
}: Readonly<{
  ctx: Context;
  current?: string;
  onRename: (title: string) => void;
  busy: boolean;
}>) {
  const [open, setOpen] = useState(false);
  const [offset, setOffset] = useState(0);
  const [editing, setEditing] = useState<ChatSummary>();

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
  async function save() {
    const title = editing?.title.trim();
    if (!editing || waiting || !title) return;

    try {
      await rename.mutateAsync({ chatId: editing.id, data: { title } });
      if (editing.id === current) onRename(title);
      setEditing(undefined);
      confirmed("Chat renamed.", "history");
      await chats.refetch();
    } catch (e) {
      notifyError((e as Error).message);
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
          setOffset(0);
          setEditing(undefined);

          setOpen(true);
        }}
      >
        <Icon icon={HistoryIcon} />
        <span>History</span>
      </Button>
      {open && (
        <Dialog
          className="pg-history"
          toasterId="history"
          title="Chat history"
          closeLabel="Close history"
          onDismiss={() => setOpen(false)}
        >
          <small>
            Conversations are saved in this workspace until deleted.
          </small>

          {chats.isLoading && (
            <output className="status-block">Loading conversations…</output>
          )}
          {chats.isError && (
            <ErrorToast message={(chats.error as unknown as Error).message} />
          )}
          {chats.data && !chats.data.items.length && (
            <p>No saved conversations yet.</p>
          )}
          <div className="pg-chats">
            {chats.data?.items.map((chat) =>
              editing?.id === chat.id ? (
                <Form
                  className="pg-chat-row"
                  key={chat.id}
                  onSubmit={() => {
                    void save();
                  }}
                >
                  <Input
                    autoFocus
                    aria-label="Chat name"
                    maxLength={120}
                    value={editing.title}
                    onChange={(e) =>
                      setEditing({ ...chat, title: e.target.value })
                    }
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
                      setEditing(undefined);
                    }}
                  />
                </Form>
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
                      setEditing(chat);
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
                          confirmed("Chat deleted.");
                          return;
                        }
                        confirmed("Chat deleted.", "history");
                        if (offset && chats.data?.items.length === 1)
                          setOffset(offset - limit);
                        else await chats.refetch();
                      } catch (e) {
                        return (e as Error).message;
                      }
                    }}
                  >
                    This permanently removes the chat, all its turns and
                    attached files from your workspace. Usage records remain in
                    Logs.
                  </Confirm>
                </div>
              ),
            )}
          </div>
          {(!!offset || chats.data?.more) && (
            <div className="pg-pages">
              <Button
                disabled={waiting || !offset}
                onClick={() => setOffset(offset - limit)}
              >
                Newer
              </Button>
              <Button
                disabled={waiting || !chats.data?.more}
                onClick={() => setOffset(offset + limit)}
              >
                Older
              </Button>
            </div>
          )}
        </Dialog>
      )}
    </>
  );
}
