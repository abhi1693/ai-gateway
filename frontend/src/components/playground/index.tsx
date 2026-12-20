"use client";
import { useEffect, useState } from "react";
import { Link } from "@/ui/atoms";
import {
  useGetPlaygroundChat,
  useGetWorkspaceJob,
  useGetWorkspaceJobResult,
  type WorkspaceJob,
  type ChatDetail,
} from "@/lib/api/generated";
import { Workspace, type Context } from "../workspace";
import { lastPrompt, media, documents } from "../media/attachments";
import { savedPhoto, type Photo } from "../media/image-inputs";
import { JobError } from "../jobs/shared";
import { playgroundDefaults, type PlaygroundDefaults } from "./links";
import {
  toLines,
  defaults,
  savedOptions,
  str,
  responseLine,
  type Line,
  type Options,
  type Payload,
} from "./model";
import { Studio } from "./studio";

export type Start = {
  chat?: ChatDetail;
  options: Options;
  token?: string;
  draft?: string;
  messages?: Line[];
  source?: Photo;
  from?: WorkspaceJob;
  origin?: string;
} & PlaygroundDefaults;

function CannotOpen({ error }: { error: unknown }) {
  return (
    <>
      <h1>Playground</h1>
      <JobError error={error} />
      <Link href="/playground" variant="secondary">
        New chat
      </Link>
    </>
  );
}

function JobDraft({
  ctx,
  job,
  result,
  continuing,
  imageIndex,
}: {
  ctx: Context;
  job: WorkspaceJob;
  result?: Payload;
  continuing: boolean;
  imageIndex: number;
}) {
  const [photo, setPhoto] = useState<Photo>();
  const [error, report] = useState("");
  useEffect(() => {
    if (!imageIndex || !result) return;
    let active = true;
    const file = responseLine(result, job.id)?.files?.[imageIndex - 1];
    if (file?.kind !== "image") {
      report("The image is unavailable.");
      return;
    }
    savedPhoto(file.filename, file.url)
      .then((p) => {
        if (active) setPhoto(p);
      })
      .catch((e) => {
        if (active) report(e.message);
      });
    return () => {
      active = false;
    };
  }, [result, imageIndex, job.id]);
  if (error)
    return (
      <>
        <p role="alert">{error}</p>
        <Link href={"/jobs/" + job.id}>Back to job</Link>
      </>
    );
  if (imageIndex && !photo) return <p role="status">Opening source image…</p>;
  const requested = str(result?.requested_output);
  const messages = toLines(result?.input_messages, true)
    .filter((m) => m.text)
    .map((m) => ({ ...m, attachments: undefined }));
  const answer = result ? responseLine(result, job.id) : null;
  const output =
    requested === "audio"
      ? (answer?.files?.find((f) => f.kind === "audio")?.ext ?? "auto")
      : requested === "mp4"
        ? "video"
        : requested;
  if (continuing && answer?.text)
    messages.push({ ...answer, files: undefined, attachments: undefined });
  const initial: Start = {
    from: job,
    token: job.token_id,
    target: job.target ?? undefined,
    source: photo,
    origin: photo
      ? "Using this job’s image as the source."
      : continuing
        ? "Only visible messages were copied. Attach any files needed again."
        : result
          ? "Reusing the last prompt. Review the options and reattach any files."
          : "The original input expired. Enter a new prompt.",
    options: {
      ...defaults,
      search: !photo && result?.web_search_requested === true,
      output: photo
        ? "image"
        : !continuing &&
            (Object.hasOwn(media, output) ||
              Object.hasOwn(documents, output) ||
              output === "text")
          ? output
          : "auto",
    },
    messages: continuing ? messages : [],
    draft: continuing || photo ? "" : lastPrompt(result?.input_messages),
  };
  return <Studio ctx={ctx} initial={initial} />;
}

function Load({ ctx }: { ctx: Context }) {
  const [params] = useState(() => new URLSearchParams(location.search));
  const id = params.get("chat") || "";
  const jobId =
    params.get("job") || params.get("restart") || params.get("from") || "";
  const number = Number(params.get("turn") ?? "0");
  const index = Number(params.get("image") ?? "0");
  const valid = /^[0-9a-f]{32}$/;
  const fromJob = !id && valid.test(jobId);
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
    { query: { ...query, enabled: valid.test(id) } },
  );
  const job = useGetWorkspaceJob(jobId, {
    query: { ...query, enabled: fromJob },
  });
  const result = useGetWorkspaceJobResult(jobId, {
    query: { ...query, enabled: withResult },
  });
  if ((id && !valid.test(id)) || (jobId && !valid.test(jobId)))
    return (
      <>
        <p role="alert">Invalid workspace link.</p>
        <Link href="/playground">New chat</Link>
      </>
    );
  if (id) {
    if (chat.isError) return <CannotOpen error={chat.error} />;
    if (!chat.data) return <p role="status">Opening conversation…</p>;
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
      return <p role="status">Opening job…</p>;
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
          image: entry.settings ?? {},
        },
      }}
    />
  );
}

export function Playground() {
  return (
    <Workspace title="Playground" customHeader>
      {(ctx) => <Load ctx={ctx} key={ctx.data.owner} />}
    </Workspace>
  );
}
