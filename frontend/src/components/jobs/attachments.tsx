import { useRef } from "react";
import { FileText, Paperclip, X } from "lucide-react";
import type { JobModalities, SimulationImage } from "@/lib/api/generated";
import { Button, Icon, IconButton, Input } from "@/ui/atoms";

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
  const word = lead
    .match(
      /\b(?:mp4|videos?|movie|animation|reel|voice[ -]?over|narration|mp3|wav|audio|image|picture|illustration|photo|pdf|docx|word document|excel|xlsx|spreadsheet|csv|tsv)\b/i,
    )?.[0]
    .toLowerCase();
  if (!word) return "";
  if (/^(?:mp4|videos?|movie|animation|reel)$/.test(word)) return "video";
  if (/^(?:voice[ -]?over|narration|mp3|audio|wav)$/.test(word))
    return word === "mp3" ? "mp3" : "wav";
  if (/^(?:image|illustration|picture|photo)$/.test(word)) return "image";
  if (word === "word document") return "docx";
  if (word === "spreadsheet" || word === "excel") return "xlsx";
  return word;
}

const types: Record<string, string> = {
  png: "image",
  jpg: "image",
  jpeg: "image",
  gif: "image",
  webp: "image",
  wav: "audio",
  mp3: "audio",
  mp4: "video",
};
export const mode = (value: string) =>
  value === "mp3" || value === "wav"
    ? "audio"
    : value in media
      ? value
      : "text";
const ext = (f: File) => f.name.split(".").pop()?.toLowerCase() ?? "";
export function fileSize(size: number) {
  if (size < 1024) return size + " B";
  if (size < 1024 * 1024) return Math.ceil(size / 1024) + " KiB";
  return (size / 1024 / 1024).toFixed(1) + " MiB";
}

export type VideoSettings = { aspect_ratio?: string; duration?: number };
export type ImageSettings = {
  size?: string;
  aspect_ratio?: string;
  quality?: NonNullable<SimulationImage["quality"]>;
};
export type ImageRequest = ImageSettings & {
  action?: "edit" | "generate";
  mask?: string;
  preserve_unmasked?: boolean;
};

export function compatible(
  variants: JobModalities[] | undefined,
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
      files.every((f) => !inputs || inputs.includes(types[ext(f)] ?? "text")),
  );
}

export function supportNote(
  variants: JobModalities[] | undefined,
  files: File[],
  output: string,
) {
  if (!variants?.length) return null;
  const requested = mode(output);
  if (
    output === "mp3" &&
    !compatible(variants, [], output, false) &&
    compatible(variants, [], "wav", false)
  )
    return "This provider returns WAV audio. Select WAV or a model with MP3 output.";
  const unconfirmed = variants.some(
    (v) =>
      (requested === "audio" && !v.output_modalities) ||
      (!v.input_modalities && files.some((f) => types[ext(f)])),
  );
  if (unconfirmed)
    return "Media support is unconfirmed. The provider may reject this request.";
  const unsupported = Object.keys(media)
    .filter(
      (v, i, all) =>
        all.findIndex((a) => mode(a) === mode(v)) === i &&
        !all.some(
          (other) =>
            mode(other) === mode(v) && compatible(variants, [], other, false),
        ),
    )
    .map(mode);
  if (unsupported.length)
    return (
      "For " +
      new Intl.ListFormat("en", { type: "disjunction" }).format(unsupported) +
      " output, choose another target."
    );
  return null;
}

export async function promptBody(
  text: string,
  files: (File | { file: File; url: string })[],
  output: string,
  search: boolean,
  voice: string,
  video?: VideoSettings,
  image?: ImageRequest,
) {
  const content = files.length
    ? [
        { type: "text", text },
        ...(await Promise.all(
          files.map((item) =>
            "url" in item
              ? {
                  type: "file",
                  file: { filename: item.file.name, file_data: item.url },
                }
              : readFile(item),
          ),
        )),
      ]
    : text;
  const result = mode(output);
  return {
    messages: [{ role: "user", content }],
    ...(search ? { web_search_options: {} } : {}),
    ...(output in documents ? { output_file: { format: output } } : {}),
    ...(output === "text" ? { modalities: ["text"] } : {}),
    ...(result !== "text"
      ? { modalities: result === "video" ? ["video"] : ["text", result] }
      : {}),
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

function readFile(file: File) {
  return new Promise<{
    type: "file";
    file: { filename: string; file_data: string };
  }>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () =>
      resolve({
        type: "file",
        file: {
          filename: file.name,
          file_data: String(reader.result).split(",")[1],
        },
      });
    reader.onerror = reader.onabort = () =>
      reject(
        new Error("Could not read " + file.name + ". Attach the file again."),
      );
    reader.readAsDataURL(file);
  });
}

export function Attachments({
  files,
  setFiles,
  error,
  disabled,
}: {
  files: File[];
  setFiles: (files: File[]) => void;
  error: (value: string) => void;
  disabled: boolean;
}) {
  const picker = useRef<HTMLInputElement>(null);
  function add(next: File[]) {
    if (
      next.length > 6 ||
      next.reduce((n, f) => n + f.size, 0) > 5 * 1024 * 1024
    )
      return error("Attach up to six files totaling 5 MiB.");
    for (const file of next) {
      if (!file.size) return error(file.name + " is empty.");
      if (
        !Object.hasOwn(types, ext(file)) &&
        !Object.hasOwn(documents, ext(file))
      )
        return error("Unsupported file type for " + file.name + ".");
    }
    setFiles(next);
  }
  return (
    <div className="wide job-attachments">
      <div className="job-actions">
        <Input
          type="file"
          multiple
          hidden
          aria-label="Attachments"
          ref={picker}
          accept={[...Object.keys(documents), ...Object.keys(types)]
            .map((v) => "." + v)
            .join(",")}
          disabled={disabled}
          onChange={(e) => {
            add([...files, ...Array.from(e.target.files ?? [])]);
            e.target.value = "";
          }}
        />
        <Button
          type="button"
          disabled={disabled}
          onClick={() => picker.current?.click()}
        >
          <Icon icon={Paperclip} />
          Attach files
        </Button>
        <small>Up to 6 files · 5 MiB total</small>
      </div>
      <small>
        PDF, Word, Excel, CSV, TSV, text, Markdown, JSON, images, WAV, MP3 or
        MP4. Documents send extracted text only.
      </small>
      {files.length > 0 && (
        <ul>
          {files.map((f, i) => (
            <li key={i}>
              <Icon icon={FileText} />
              <span>{f.name}</span>
              <small>{fileSize(f.size)}</small>
              <IconButton
                variant="quiet"
                icon={X}
                label={"Remove " + f.name}
                disabled={disabled}
                onClick={() => setFiles(files.filter((_, n) => n !== i))}
              />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
