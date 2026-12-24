"use client";

import { useEffect, useState } from "react";
import { Link } from "@/ui/atoms";
import type { WorkspaceJob } from "@/lib/api/generated";
import type { Context } from "@/components/workspace/context";
import { lastPrompt, media, documents } from "@/components/media/formats";
import { savedPhoto, type Photo } from "@/components/media/image-inputs";
import { toLines, defaults, str, responseLine, type Payload } from "./model";
import { Studio } from "./studio";
import type { Start } from "./start";

export function JobDraft({
  ctx,
  job,
  result,
  continuing,
  imageIndex,
}: Readonly<{
  ctx: Context;
  job: WorkspaceJob;
  result?: Payload;
  continuing: boolean;
  imageIndex: number;
}>) {
  const [photo, setPhoto] = useState<Photo>();
  const [error, setError] = useState("");
  useEffect(() => {
    if (!imageIndex || !result) return;
    let active = true;
    const file = responseLine(result, job.id)?.files?.[imageIndex - 1];
    if (file?.kind !== "image") {
      setError("The image is unavailable.");
      return;
    }
    savedPhoto(file.filename, file.url)
      .then((p) => {
        if (active) setPhoto(p);
      })
      .catch((e) => {
        if (active) setError(e.message);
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
  if (imageIndex && !photo)
    return <output className="status-block">Opening source image…</output>;
  const requested = str(result?.requested_output);
  const messages = toLines(result?.input_messages, true)
    .filter((m) => m.text)
    .map((m) => ({ ...m, attachments: undefined }));
  const answer = result ? responseLine(result, job.id) : null;
  let output;
  if (requested === "audio")
    output = answer?.files?.find((f) => f.kind === "audio")?.ext ?? "auto";
  else if (requested === "mp4") output = "video";
  else output = requested;
  if (continuing && answer?.text)
    messages.push({ ...answer, files: undefined, attachments: undefined });
  const draftOutput = () => {
    if (photo) return "image";
    return !continuing &&
      (Object.hasOwn(media, output) ||
        Object.hasOwn(documents, output) ||
        output === "text")
      ? output
      : "auto";
  };
  function sourceHint() {
    if (photo) return "Using this job’s image as the source.";
    if (continuing)
      return "Only visible messages were copied. Attach any files needed again.";
    return result
      ? "Reusing the last prompt. Review the options and reattach any files."
      : "The original input expired. Enter a new prompt.";
  }
  const initial: Start = {
    from: job,
    token: job.token_id,
    target: job.target ?? undefined,
    source: photo,
    origin: sourceHint(),
    options: {
      ...defaults,
      search: !photo && result?.web_search_requested === true,
      searchEngine:
        result?.web_search_provider === "searxng" ? "searxng" : "provider",
      output: draftOutput(),
    },
    messages: continuing ? messages : [],
    draft: continuing || photo ? "" : lastPrompt(result?.input_messages),
  };
  return <Studio ctx={ctx} initial={initial} />;
}
