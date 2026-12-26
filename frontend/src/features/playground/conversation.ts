import { useEffect, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import {
  cancelPlaygroundTurn,
  getPlaygroundChat,
  useGetPlaygroundChat,
  type ChatDetail,
  type SendChat,
} from "@/lib/api/generated";
import { scopedHref } from "@/lib/navigation";
import { newKey } from "./inference";
import type { Context } from "@/features/workspace/context";
import { chatURL, line, str, toLines, type Line, type Payload } from "./model";
import { send } from "./transport";

export function useConversation(
  ctx: Context,
  initial: ChatDetail | null,
  onSaved: (item: ChatDetail) => void,
) {
  const [value, setValue] = useState<ChatDetail | null>(initial);
  const [live, setLive] = useState<Line[] | null>(null);
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState("");
  const [validation, setValidation] = useState<Payload | null>(null);
  const controller = useRef<AbortController | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      controller.current?.abort();
    };
  }, []);

  const chatId = value?.chat.id;
  const watching = value?.status === "running";
  const poll = useGetPlaygroundChat(
    chatId ?? "",
    value ? { number: value.number } : undefined,
    {
      query: {
        enabled: watching,
        refetchInterval: watching ? 1500 : false,
        staleTime: 0,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
        retry: false,
      },
    },
  );
  useEffect(() => {
    if (watching && poll.data && poll.data.status !== "running") {
      setValue(poll.data);
      onSaved(poll.data);
    }
  }, [watching, poll.data, onSaved]);
  function navigate(id: string) {
    if (alive.current)
      window.history.replaceState(
        window.history.state,
        "",
        scopedHref(chatURL(id)),
      );
  }

  // Stop or a network interruption can precede the response headers.
  // Look up the client-generated turn ID without replaying inference.
  async function recoverTurn(body: SendChat, accepted: string, issue: string) {
    let saved: ChatDetail;
    try {
      saved = await getPlaygroundChat(accepted || body.chat_id || body.turn_id);
    } catch {
      if (alive.current)
        setError(
          accepted
            ? "Could not load the saved turn. Reopen this chat before retrying."
            : issue,
        );
      return;
    }
    if (!alive.current) return;
    if (saved.chat.head !== body.turn_id) {
      setError(
        accepted
          ? "Another turn was added. Reopen this chat from history."
          : issue,
      );
      return;
    }
    navigate(saved.chat.id);
    setValue(saved);
    onSaved(saved);
    if (!["completed", "failed", "cancelled"].includes(saved.status))
      setError(issue);
  }

  const execute = useMutation({
    mutationFn: async (body: SendChat) => {
      const cancel = new AbortController();
      controller.current = cancel;
      const messages = toLines(body.request.input ?? body.request.messages);
      const answer = {
        ...line("assistant", ""),
        model: str(body.request.model),
      };
      const checking = !!body.validate_only;
      let accepted = "";
      if (!checking) {
        setLive(messages);
        setStreaming(false);
      }
      setError("");
      setValidation(null);
      let issue = "",
        interrupted = false;
      try {
        const result = await send(
          body,
          ctx.options,
          cancel.signal,
          (id) => {
            accepted = id;
            navigate(id);
          },
          (text) => {
            if (!alive.current) return;
            setStreaming(true);
            setLive([...messages, { ...answer, text }]);
          },
        );
        if (checking && result && alive.current) setValidation(result);
      } catch (e) {
        interrupted = cancel.signal.aborted || e instanceof TypeError;
        issue = cancel.signal.aborted
          ? "Request stopped."
          : (e as Error).message;
        if (checking && alive.current)
          setValidation({ valid: false, error: issue });
      }
      try {
        if (!alive.current || checking) return;
        if (accepted || interrupted) await recoverTurn(body, accepted, issue);
        else setError(issue);
      } finally {
        setLive(null);
        controller.current = null;
      }
    },
    // An offline Send should fail immediately, not run later on reconnect.
    networkMode: "always",
    retry: false,
    gcTime: 0,
  });
  function run(token: string, request: Payload, action?: "validate" | "retry") {
    if (controller.current || watching || execute.isPending || ctx.busy) return;
    execute.mutate({
      token_id: token,
      revision: ctx.data.revision,
      request,
      turn_id: newKey(),
      chat_id: chatId,
      head: value?.chat.head,
      validate_only: action === "validate",
      ...(action === "retry" && { bypass_response_cache: true }),
    });
  }
  let stop;
  if (
    watching &&
    value?.request.background &&
    value.number === value.chat.turns
  )
    stop = async () => {
      try {
        await cancelPlaygroundTurn(value.chat.id, value.chat.head, ctx.options);
        setError("");
        await poll.refetch();
      } catch {
        setError(
          "Could not stop the background response. Check its status before retrying.",
        );
      }
    };
  else if (live && !execute.variables?.request.background)
    stop = () => controller.current?.abort();
  return {
    value,
    live,
    streaming,
    run,
    busy: !!live || execute.isPending || watching || ctx.busy,
    checking: execute.isPending && !!execute.variables.validate_only,
    error:
      poll.isError && watching
        ? "Could not refresh this turn. Reopen it from history."
        : error,
    validation,
    report: setError,
    clearValidation: setValidation,
    clear: () => {
      setError("");
      setValidation(null);
    },
    stop,
    rename: (title: string) =>
      setValue((item) =>
        item ? { ...item, chat: { ...item.chat, title } } : null,
      ),
  };
}
