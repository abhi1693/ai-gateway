"use client";

import { useState } from "react";
import { Link } from "@/ui/atoms";
import {
  useGetPlaygroundChat,
  useGetWorkspaceJob,
  useGetWorkspaceJobResult,
} from "@/lib/api/generated";
import type { Context } from "@/features/workspace/context";
import { playgroundDefaults } from "./links";
import { defaults, savedOptions, str } from "./model";
import { Studio } from "./studio";
import { CannotOpen } from "./cannot-open";
import { JobDraft } from "./job-draft";

const validId = /^[0-9a-f]{32}$/;
const query = {
  refetchOnWindowFocus: false,
  refetchOnReconnect: false,
  retry: false,
  gcTime: 0,
};

function positiveIndex(raw: string | null) {
  const index = Number(raw);
  return Number.isSafeInteger(index) && index > 0 ? index : 0;
}

type SavedProps = Readonly<{
  ctx: Context;
  id: string;
  params: URLSearchParams;
}>;

function SavedChat({ ctx, id, params }: SavedProps) {
  const number = positiveIndex(params.get("turn"));
  const chat = useGetPlaygroundChat(id, number ? { number } : undefined, {
    query,
  });
  if (chat.isError) return <CannotOpen error={chat.error} />;
  if (!chat.data)
    return <output className="status-block">Opening conversation…</output>;
  return (
    <Studio
      ctx={ctx}
      initial={{
        chat: chat.data,
        token: chat.data.token_id,
        options: savedOptions(chat.data.request),
        target: str(chat.data.request.model),
      }}
    />
  );
}

function SavedJob({ ctx, id, params }: SavedProps) {
  const withResult = !params.has("restart");
  const job = useGetWorkspaceJob(id, { query });
  const result = useGetWorkspaceJobResult(id, {
    query: { ...query, enabled: withResult },
  });
  if (job.isError) return <CannotOpen error={job.error} />;
  if (withResult && result.isError) return <CannotOpen error={result.error} />;
  if (!job.data || (withResult && !result.data))
    return <output className="status-block">Opening job…</output>;
  return (
    <JobDraft
      ctx={ctx}
      job={job.data}
      result={withResult ? result.data : undefined}
      continuing={withResult && params.has("job")}
      imageIndex={withResult ? positiveIndex(params.get("image")) : 0}
    />
  );
}

export function LoadPlayground({ ctx }: Readonly<{ ctx: Context }>) {
  const [params] = useState(() => new URLSearchParams(location.search));
  const ids = ["chat", "job", "restart", "from"].flatMap((key) =>
    params.getAll(key),
  );
  if (ids.length) {
    if (ids.length !== 1 || !validId.test(ids[0]))
      return (
        <>
          <p role="alert">Invalid workspace link.</p>
          <Link href="/playground">New chat</Link>
        </>
      );
    const id = encodeURIComponent(ids[0]);
    return params.has("chat") ? (
      <SavedChat ctx={ctx} id={id} params={params} />
    ) : (
      <SavedJob ctx={ctx} id={id} params={params} />
    );
  }
  const entry = playgroundDefaults(params);
  return (
    <Studio
      ctx={ctx}
      initial={{
        ...entry,
        options: {
          ...defaults,
          output: entry.image ? "image" : "auto",
        },
      }}
    />
  );
}
