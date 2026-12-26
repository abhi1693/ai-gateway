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
  id: string;
  transcript?: string;
  kind: "image" | "document" | "audio" | "video";
  ext: string;
  url: string;
  filename: string;
};

type ResultMessage = {
  images?: unknown;
  videos?: unknown;
  files?: unknown;
  audio?: { format?: string; data?: string; transcript?: unknown };
};

function imageExtension(url: string) {
  if (url.startsWith("data:image/png;base64,iVBORw0KGgo")) return "png";
  if (url.startsWith("data:image/gif;base64,R0lGOD")) return "gif";
  if (url.startsWith("data:image/jpeg;base64,/9j/")) return "jpg";
  if (url.startsWith("data:image/webp;base64,UklGR")) return "webp";
  return null;
}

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
      const ext = imageExtension(url);
      if (ext)
        files.push({
          id: id + "/image/" + i,
          kind: "image",
          ext,
          url,
          filename: name(i, ext),
        });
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
          id: id + "/video/" + i,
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
    files.push({
      id: id + "/audio",
      kind: "audio",
      ext,
      url,
      filename: name(0, ext),
      transcript:
        typeof audio.transcript === "string"
          ? audio.transcript.trim()
          : undefined,
    });
  }
  if (Array.isArray(message?.files))
    message.files.forEach((item, i) => {
      const filename: unknown = item?.file?.filename;
      const url: unknown = item?.file?.file_data;
      if (typeof filename !== "string" || typeof url !== "string") return;
      const ext = filename.slice(filename.lastIndexOf(".") + 1).toLowerCase();
      if (
        Object.hasOwn(downloads, ext) &&
        url.startsWith("data:" + downloads[ext] + ";base64,")
      ) {
        files.push({
          id: id + "/file/" + i,
          kind: "document",
          ext,
          url,
          filename,
        });
      }
    });
  return files;
}
