"use client";

import { Download, FileText } from "lucide-react";
import { Button, Icon, Image, Link } from "@/ui/atoms";
import { MediaResult } from "./media-result";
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
      {items.map(({ id, kind, ext, url, filename, transcript }, i) => (
        <figure className={"job-asset job-" + kind} key={id}>
          {kind === "image" && (
            <Image src={url} alt={"Generated image " + (i + 1)} />
          )}
          {(kind === "audio" || kind === "video") && (
            <MediaResult kind={kind} src={url} transcript={transcript} />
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
