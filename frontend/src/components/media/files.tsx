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
import type { Artifact } from "./result";

export function Files({
  jobId,
  items,
  onEdit,
}: Readonly<{
  jobId?: string;
  items: Artifact[];
  onEdit?: (file: Artifact) => void;
}>) {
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
