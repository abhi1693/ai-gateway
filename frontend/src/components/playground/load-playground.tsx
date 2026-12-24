"use client";

import { useState } from "react";
import { Link } from "@/ui/atoms";
import {
  useGetPlaygroundChat,
  useGetWorkspaceJob,
  useGetWorkspaceJobResult,
} from "@/lib/api/generated";
import type { Context } from "@/components/workspace/context";
import { playgroundDefaults } from "./links";
import { defaults, savedOptions, str } from "./model";
import { Studio } from "./studio";
import { CannotOpen } from "./cannot-open";
import { JobDraft } from "./job-draft";

export function LoadPlayground({ ctx }: Readonly<{ ctx: Context }>) {
  const [params] = useState(() => new URLSearchParams(location.search));
  const rawId = params.get("chat") || "";
  const rawJobId =
    params.get("job") || params.get("restart") || params.get("from") || "";
  const number = Number(params.get("turn") ?? "0");
  const index = Number(params.get("image") ?? "0");
  const valid = /^[0-9a-f]{32}$/;
  const id = valid.test(rawId) ? rawId : "";
  const jobId = valid.test(rawJobId) ? rawJobId : "";
  const fromJob = !rawId && !!jobId;
  const withResult = fromJob && !params.has("restart");
  const query = {
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: false,
    gcTime: 0,
  };
  const chat = useGetPlaygroundChat(
    id,
    Number.isSafeInteger(number) && number > 0 ? { number } : undefined,
    { query: { ...query, enabled: !!id } },
  );
  const job = useGetWorkspaceJob(jobId, {
    query: { ...query, enabled: fromJob },
  });
  const result = useGetWorkspaceJobResult(jobId, {
    query: { ...query, enabled: withResult },
  });
  if ((rawId && !id) || (rawJobId && !jobId))
    return (
      <>
        <p role="alert">Invalid workspace link.</p>
        <Link href="/playground">New chat</Link>
      </>
    );
  if (id) {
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
  if (fromJob) {
    if (job.isError || result.isError)
      return <CannotOpen error={job.error ?? result.error} />;
    if (!job.data || (withResult && !result.data))
      return <output className="status-block">Opening job…</output>;
    return (
      <JobDraft
        ctx={ctx}
        job={job.data}
        result={result.data}
        continuing={params.has("job")}
        imageIndex={Number.isSafeInteger(index) && index > 0 ? index : 0}
      />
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
