"use client";
import { visit } from "@/lib/navigation";
import { useRef, useState, type FormEvent } from "react";
import { Download, FileText, Paperclip, Send } from "lucide-react";
import {
  type WorkspaceJob,
  useContinueWorkspaceJob,
} from "@/lib/api/generated";
import {
  Button,
  Icon,
  Image,
  Link,
  Textarea,
  AudioPlayer,
  VideoPlayer,
} from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import type { Context } from "../workspace";
import { jobTokens, newKey, problem } from "./shared";
import { fileSize } from "./attachments";

export function Transcript({ messages }: { messages: unknown }) {
  if (!Array.isArray(messages)) return null;
  const turns = messages.filter(
    (m) =>
      (m?.role === "user" || m?.role === "assistant") &&
      typeof m.content === "string",
  );
  if (!turns.length) return null;
  return (
    <ol aria-label="Conversation" className="job-turns">
      {turns.map((turn, i) => (
        <li key={i}>
          <strong>
            {turn.role === "user"
              ? i === 0
                ? "Your prompt"
                : "You"
              : "Assistant"}
          </strong>
          {turn.content && <p>{turn.content}</p>}
          {Array.isArray(turn.attachments) &&
            turn.attachments.map(
              (
                file: {
                  filename: string;
                  bytes: number;
                  purpose?: string;
                  preserve_unmasked?: boolean;
                },
                j: number,
              ) => (
                <small key={j}>
                  <Icon icon={Paperclip} />
                  <span>
                    {file.purpose && (
                      <strong>
                        {file.purpose === "mask"
                          ? "Edit mask"
                          : file.purpose === "source"
                            ? "Source"
                            : "Reference " +
                              (turn.attachments[0]?.purpose === "source"
                                ? j
                                : j + 1)}{" "}
                        ·{" "}
                      </strong>
                    )}
                    {file.filename}
                  </span>
                  {fileSize(file.bytes)}
                  {file.preserve_unmasked && (
                    <span>Unmasked pixels preserved</span>
                  )}
                </small>
              ),
            )}
        </li>
      ))}
    </ol>
  );
}

export function FollowUp({ job, ctx }: { job: WorkspaceJob; ctx: Context }) {
  const [content, setContent] = useState("");
  const key = useRef("");
  const [error, setError] = useState("");
  const submit = useContinueWorkspaceJob({
    request: ctx.options,
    mutation: { gcTime: 0 },
  });
  if (
    !job.input_available ||
    !jobTokens(ctx.data.tokens).available.some((t) => t.id === job.token_id)
  )
    return null;
  const busy = submit.isPending || submit.isSuccess;
  async function reply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !content.trim()) return;
    key.current ||= newKey();
    setError("");
    try {
      const next = await submit.mutateAsync({
        jobId: job.id,
        data: {
          revision: ctx.data.revision,
          token_id: job.token_id,
          content,
          idempotency_key: key.current,
        },
      });
      visit("/jobs/" + next.id);
    } catch (e) {
      setError(problem(e));
    }
  }
  return (
    <form
      onSubmit={reply}
      autoComplete="off"
      className="job-reply"
      aria-busy={busy}
    >
      <Field
        className="wide"
        label="Follow-up"
        hint="Starts a new job with the same target, token, conversation, input files and settings. Provider charges may apply."
      >
        {(props) => (
          <Textarea
            {...props}
            rows={2}
            value={content}
            spellCheck={false}
            required
            disabled={busy}
            placeholder="Ask another question…"
            onChange={(e) => {
              setContent(e.target.value);
              setError("");
              key.current = "";
            }}
          />
        )}
      </Field>
      {error && (
        <div role="alert" className="wide">
          {error}
        </div>
      )}
      <div className="actions wide">
        <Button
          variant="primary"
          type="submit"
          disabled={busy || !content.trim()}
        >
          <Icon icon={Send} />
          {busy ? "Queuing…" : "Send follow-up"}
        </Button>
      </div>
    </form>
  );
}

const downloads: Record<string, string> = {
  pdf: "application/pdf",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  csv: "text/csv",
  tsv: "text/tab-separated-values",
  txt: "text/plain",
  md: "text/markdown",
  json: "application/json",
};
type Artifact = {
  kind: "image" | "document" | "audio" | "video";
  ext: string;
  url: string;
  filename: string;
};
type ResultMessage = {
  images?: unknown;
  videos?: unknown;
  files?: unknown;
  audio?: { format?: string; data?: string };
};
export function artifacts(id: string, message: ResultMessage | null) {
  const files: Artifact[] = [];
  function name(i: number, ext: string) {
    return "ai-gateway-" + id.slice(0, 8) + "-" + (i + 1) + "." + ext;
  }
  // Never dereference external URLs, paths, HTML or SVG from an upstream.
  if (Array.isArray(message?.images))
    message.images.forEach((item, i) => {
      const url: unknown = item?.image_url?.url;
      if (item?.type !== "image_url" || typeof url !== "string") return;
      const ext = url.startsWith("data:image/png;base64,iVBORw0KGgo")
        ? "png"
        : url.startsWith("data:image/gif;base64,R0lGOD")
          ? "gif"
          : url.startsWith("data:image/jpeg;base64,/9j/")
            ? "jpg"
            : url.startsWith("data:image/webp;base64,UklGR")
              ? "webp"
              : null;
      if (ext) files.push({ kind: "image", ext, url, filename: name(i, ext) });
    });
  if (Array.isArray(message?.videos))
    message.videos.forEach((item, i) => {
      const url: unknown = item?.video_url?.url;
      if (
        item?.type === "video_url" &&
        typeof url === "string" &&
        url.startsWith("data:video/mp4;base64,")
      )
        files.push({
          kind: "video",
          ext: "mp4",
          url,
          filename: name(i, "mp4"),
        });
    });
  const audio = message?.audio;
  const ext = audio?.format;
  if ((ext === "mp3" || ext === "wav") && typeof audio?.data === "string") {
    const url =
      "data:audio/" +
      (ext === "mp3" ? "mpeg" : "wav") +
      ";base64," +
      audio.data;
    files.push({ kind: "audio", ext, url, filename: name(0, ext) });
  }
  if (Array.isArray(message?.files))
    message.files.forEach((item) => {
      const filename: unknown = item?.file?.filename;
      const url: unknown = item?.file?.file_data;
      if (typeof filename !== "string" || typeof url !== "string") return;
      const ext = filename.split(".").pop()?.toLowerCase() ?? "";
      if (
        Object.hasOwn(downloads, ext) &&
        url.startsWith("data:" + downloads[ext] + ";base64,")
      ) {
        files.push({ kind: "document", ext, url, filename });
      }
    });
  return files;
}

export function Files({ jobId, items }: { jobId: string; items: Artifact[] }) {
  return (
    <>
      {items.map(({ kind, ext, url, filename }, i) => (
        <figure className={"job-asset job-" + kind} key={i}>
          {kind === "image" && (
            <Image src={url} alt={"Generated image " + (i + 1)} />
          )}
          {kind === "audio" && (
            <AudioPlayer src={url} aria-label="Generated audio" />
          )}
          {kind === "video" && (
            <VideoPlayer src={url} aria-label="Generated video" />
          )}
          <figcaption>
            {kind === "document" && (
              <span>
                <Icon icon={FileText} />
                {filename}
              </span>
            )}
            <Link variant="secondary" href={url} download={filename}>
              <Icon icon={Download} />
              Download {ext.toUpperCase()}
              {items.filter((f) => f.kind === kind).length > 1
                ? " " + (i + 1)
                : ""}
            </Link>
            {kind === "image" && ext !== "gif" && (
              <Link
                variant="secondary"
                href={"/jobs/add?from=" + jobId + "&image=" + (i + 1)}
              >
                Edit image
                {items.filter((f) => f.kind === kind).length > 1
                  ? " " + (i + 1)
                  : ""}
              </Link>
            )}
          </figcaption>
        </figure>
      ))}
    </>
  );
}
