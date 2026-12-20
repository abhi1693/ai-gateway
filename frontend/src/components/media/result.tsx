"use client";
import { Download, FileText } from "lucide-react";
import {
  Button,
  Icon,
  Image,
  Link,
  AudioPlayer,
  VideoPlayer,
} from "@/ui/atoms";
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
export type Artifact = {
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

export function Files({
  jobId,
  items,
  onEdit,
}: {
  jobId?: string;
  items: Artifact[];
  onEdit?: (file: Artifact) => void;
}) {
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
            {onEdit && kind === "image" && ext !== "gif" && (
              <Button onClick={() => onEdit(items[i])}>
                Edit image
                {items.filter((f) => f.kind === kind).length > 1
                  ? " " + (i + 1)
                  : ""}
              </Button>
            )}
            {jobId && kind === "image" && ext !== "gif" && (
              <Link
                variant="secondary"
                href={"/playground?from=" + jobId + "&image=" + (i + 1)}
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
