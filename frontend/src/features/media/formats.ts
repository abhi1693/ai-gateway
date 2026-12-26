import type { TargetVariant } from "@/lib/api/generated";

export const documents: Record<string, string> = {
  pdf: "PDF document",
  docx: "Word (.docx)",
  xlsx: "Excel (.xlsx)",
  csv: "CSV",
  tsv: "TSV",
  txt: "Plain text (.txt)",
  md: "Markdown (.md)",
  json: "JSON file",
};
export const media: Record<string, string> = {
  image: "Image",
  wav: "Audio (.wav)",
  mp3: "Audio (.mp3)",
  video: "Video (.mp4)",
};
export function lastPrompt(input: unknown): string {
  if (!Array.isArray(input)) return "";
  const turn = input.findLast((m) => m?.role === "user");
  return typeof turn?.content === "string" ? turn.content : "";
}

// A suggestion in the form only. Never silently switch model or purchase media.
export function suggestedOutput(prompt: string) {
  const lead = prompt.trim().slice(0, 300);
  if (
    !/\b(?:make|create|generate|produce|render|record|export|draw|give me|save|build|design|turn .+ into)\b/i.test(
      lead,
    ) ||
    /\b(?:script|outline|storyboard|ideas?|brief|prompt|suggestions?|description|explain|summari[sz]e|code|example|steps|plan)\b/i.test(
      lead,
    )
  )
    return "";
  // Preserve the first explicit format when several are mentioned.
  const formats = [
    [/\b(?:mp4|videos?|movie|animation|reel)\b/i, "video"],
    [/\b(?:voice[ -]?over|narration|wav|audio)\b/i, "wav"],
    [/\b(?:image|picture|illustration|photo)\b/i, "image"],
    [/\b(?:docx|word document)\b/i, "docx"],
    [/\b(?:excel|xlsx|spreadsheet)\b/i, "xlsx"],
    [/\bmp3\b/i, "mp3"],
    [/\bpdf\b/i, "pdf"],
    [/\bcsv\b/i, "csv"],
    [/\btsv\b/i, "tsv"],
  ] as const;
  let first = lead.length;
  let suggestion = "";
  for (const [pattern, format] of formats) {
    const match = pattern.exec(lead);
    if (match && match.index < first) {
      first = match.index;
      suggestion = format;
    }
  }
  return suggestion;
}

export const fileTypes: Record<string, string> = {
  png: "image",
  jpg: "image",
  jpeg: "image",
  gif: "image",
  webp: "image",
  wav: "audio",
  mp3: "audio",
  mp4: "video",
};
export function mode(value: string) {
  if (value === "mp3" || value === "wav") return "audio";
  return Object.hasOwn(media, value) ? value : "text";
}
export function extension(file: File) {
  const dot = file.name.lastIndexOf(".");
  return dot < 0 ? "" : file.name.slice(dot + 1).toLowerCase();
}

// Match the gateway's printable, single-component filename rules. Ordinary
// spaces are allowed inside a name, other Unicode separators are not.
export function validFilename(name: string) {
  return (
    name.length > 0 &&
    Array.from(name).length <= 120 &&
    name.trim() === name &&
    !name.startsWith(".") &&
    !/[\\/:*?"<>|\p{C}\p{Z}]/u.test(name.replaceAll(" ", ""))
  );
}

export const filenameHelp = "Use a simple filename up to 120 characters.";

export function fileSize(size: number) {
  if (size < 1024) return size + " B";
  if (size < 1024 * 1024) return Math.ceil(size / 1024) + " KiB";
  return (size / 1024 / 1024).toFixed(1) + " MiB";
}

export type VideoSettings = { aspect_ratio?: string; duration?: number };
export type ImageSettings = {
  size?: string;
  aspect_ratio?: string;
  quality?: TargetVariant["image_qualities"][number];
};
export type ImageRequest = ImageSettings & {
  action?: "edit" | "generate";
  mask?: string;
  preserve_unmasked?: boolean;
};

export function compatible(
  variants: TargetVariant[] | undefined,
  files: File[],
  output: string,
  search: boolean,
  video?: VideoSettings,
  image?: ImageRequest,
  photos: { width: number; height: number }[] = [],
) {
  const confirmed = output === "video" || output === "image";
  if (!variants?.length) return !confirmed;
  return variants.some(
    ({
      input_modalities: inputs,
      output_modalities: outputs,
      web_search,
      audio_formats,
      image_sizes,
      image_aspect_ratios,
      image_min_inputs = 0,
      image_max_inputs = 6,
      image_min_edge = 1,
      image_max_pixels = 32 * 1024 ** 2,
      image_qualities,
      image_editing,
      image_references,
      image_mask,
      video_aspect_ratios,
      video_durations,
    }) =>
      (!search || web_search) &&
      (output !== "image" ||
        ((image?.action !== "edit" || image_editing) &&
          (files.length <= (image?.action === "edit" ? 1 : 0) ||
            image_references) &&
          (!image?.mask || image_mask))) &&
      (!image?.size || image_sizes?.includes(image.size)) &&
      (!image?.aspect_ratio ||
        image_aspect_ratios?.includes(image.aspect_ratio)) &&
      (!image ||
        (files.length >= image_min_inputs &&
          files.length <= image_max_inputs &&
          photos.every(
            ({ width, height }) =>
              Math.min(width, height) >= image_min_edge &&
              width * height <= image_max_pixels,
          ))) &&
      (!image?.quality || image_qualities?.includes(image.quality)) &&
      (!video?.aspect_ratio ||
        video_aspect_ratios?.includes(video.aspect_ratio)) &&
      (!video?.duration || video_durations?.includes(video.duration)) &&
      (mode(output) !== "audio" || audio_formats?.includes(output)) &&
      (outputs ? outputs.includes(mode(output)) : !confirmed) &&
      files.every(
        (f) => !inputs || inputs.includes(fileTypes[extension(f)] ?? "text"),
      ),
  );
}

export function outputSettings(
  output: string,
  voice: string,
  video?: VideoSettings,
  image?: ImageRequest,
) {
  const result = mode(output);
  const modalities = result === "video" ? ["video"] : ["text", result];
  return {
    ...(Object.hasOwn(documents, output)
      ? { output_file: { format: output } }
      : {}),
    ...(output === "text" ? { modalities: ["text"] } : {}),
    ...(result !== "text" ? { modalities } : {}),
    ...(result === "image" && image && Object.keys(image).length
      ? { image }
      : {}),
    ...(result === "video" && video && Object.keys(video).length
      ? { video }
      : {}),
    ...(result === "audio"
      ? { audio: { format: output, voice: voice.trim() } }
      : {}),
  };
}

export function readFile(file: File) {
  return new Promise<{
    type: "file";
    file: { filename: string; file_data: string };
  }>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result !== "string") {
        reject(new Error("Could not read " + file.name));
        return;
      }
      resolve({
        type: "file",
        file: {
          filename: file.name,
          file_data: reader.result.split(",")[1],
        },
      });
    };
    reader.onerror = reader.onabort = () =>
      reject(
        new Error("Could not read " + file.name + ". Attach the file again."),
      );
    reader.readAsDataURL(file);
  });
}
