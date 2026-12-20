import { useState } from "react";
import { Globe } from "lucide-react";
import { Button, Icon, Input, Select } from "@/ui/atoms";
import { Field } from "@/ui/molecules/fields";
import {
  Attachments,
  compatible,
  documents,
  media,
  mode,
  outputSettings,
  readFile,
  suggestedOutput,
} from "../media/attachments";
import { ImageOptions } from "../media/image-options";
import {
  imageConflict,
  ImageInputsEditor,
  imageRequest,
  orderedImages,
  type ImageInputs,
  type Photo,
} from "../media/image-inputs";
import type { PlaygroundDefaults } from "./links";
import type { Options, Part } from "./model";
import type { Targets } from "./targets";

export type UpdateOptions = (patch: Partial<Options>) => void;
export function useInputs(
  targets: Targets,
  opts: Options,
  initial?: Photo,
  plan?: PlaygroundDefaults["inputs"],
) {
  const [files, setFiles] = useState<File[]>([]);
  const [parts, setParts] = useState<Part[]>([]);
  const [photos, setPhotos] = useState<ImageInputs>({
    source: initial,
    references: [],
  });
  const [expected, setExpected] = useState(plan);
  const [reading, setReading] = useState(false);
  const [error, report] = useState("");
  const { output, search, video, voice } = opts;
  const isImage = output === "image";
  const isVideo = output === "video";
  const variants = targets.variants;
  const images = variants.filter((v) => v.output_modalities?.includes("image"));
  const videos = variants.filter((v) => v.output_modalities?.includes("video"));
  const waiting =
    isImage &&
    expected &&
    (expected.source !== !!photos.source ||
      expected.mask !== !!photos.mask ||
      expected.references !== photos.references.length);
  const picture = isImage ? imageRequest(photos, opts.image) : undefined;
  const ordered = orderedImages(photos);
  const inputs = isImage ? ordered.map((photo) => photo.file) : files;
  const videoMode = isVideo ? video : undefined;
  const hasSearch = variants.some((v) => v.web_search);
  const supports = (format: string) =>
    !targets.ready ||
    (format === "image"
      ? !!images.length
      : compatible(variants, [], format, false));
  const requiresPrompt =
    (isImage && (!!ordered.length || images.every((v) => !!v.image_backend))) ||
    (isVideo && videos.every((v) => !!v.video_backend));
  const conflict = !targets.ready
    ? ""
    : search && !hasSearch
      ? "Web search is unavailable for this target. Turn it off or choose another target."
      : isImage && files.length
        ? "Remove other attachments before working with images."
        : !isImage && (ordered.length || photos.mask)
          ? "Remove your image inputs or switch back to Image."
          : mode(output) === "audio" && !voice.trim()
            ? "Enter a voice for audio output."
            : !compatible(
                  variants,
                  inputs,
                  output,
                  search,
                  videoMode,
                  picture,
                  ordered,
                )
              ? isImage && images.length
                ? imageConflict(images, photos)
                : !supports(output)
                  ? "This target cannot return the selected format. Choose another output or target."
                  : "These files and options are unavailable together. Change the settings or target."
              : "";
  function reset(source?: Photo) {
    report("");
    setFiles([]);
    setParts([]);
    setPhotos({ references: [], source });
    setExpected(undefined);
  }
  async function attach(next: File[]) {
    report("");
    setReading(true);
    try {
      const data = await Promise.all(next.map(readFile));
      setParts(data);
      setFiles(next);
    } catch (e) {
      report((e as Error).message);
    } finally {
      setReading(false);
    }
  }
  function photosChanged(next: ImageInputs) {
    if (
      expected &&
      photos.mask &&
      next.mask &&
      photos.preserve !== next.preserve
    )
      setExpected({ ...expected, preserve: !!next.preserve });
    setPhotos(
      expected?.preserve && next.mask && !photos.mask
        ? { ...next, preserve: true }
        : next,
    );
  }
  return {
    files,
    attach,
    error,
    report,
    photos,
    photosChanged,
    expected,
    setExpected,
    waiting,
    reset,
    reading,
    setReading,
    images,
    videos,
    picture,
    hasSearch,
    supports,
    requiresPrompt,
    conflict,
    ready: !reading && !error && !waiting && !conflict,
    settings: outputSettings(output, voice, videoMode, picture),
    parts: isImage
      ? ordered.map((p) => ({
          type: "file",
          file: { filename: p.file.name, file_data: p.url },
        }))
      : parts,
  };
}
type MediaProps = {
  inputs: ReturnType<typeof useInputs>;
  opts: Options;
  update: UpdateOptions;
  busy: boolean;
  targets: Targets;
};

export function FileSettings({
  targets,
  opts,
  inputs,
  update,
  busy,
}: MediaProps) {
  const { output, video } = opts;
  const { images, videos, photos, picture, error, expected, waiting, reading } =
    inputs;
  const disabled = busy || reading;
  const ratios = [...new Set(videos.flatMap((v) => v.video_aspect_ratios))];
  const durations = [
    ...new Set(
      videos
        .filter(
          (v) =>
            !video.aspect_ratio ||
            v.video_aspect_ratios.includes(video.aspect_ratio),
        )
        .flatMap((v) => v.video_durations),
    ),
  ].sort((a, b) => a - b);
  if (output === "image")
    return (
      <section className="pg-media">
        <h3>{photos.source ? "Edit image" : "Create image"}</h3>
        {waiting && expected && (
          <div className="pg-plan">
            <small role="status">
              Match the alias simulation.{" "}
              {[
                expected.source && "Source image",
                expected.references > 0 &&
                  expected.references +
                    (expected.references === 1 ? " reference" : " references"),
                expected.mask && "PNG mask",
                expected.preserve && "Pixel protection",
              ]
                .filter(Boolean)
                .join(" · ")}
            </small>
            <Button
              variant="quiet"
              disabled={disabled}
              onClick={() => inputs.setExpected(undefined)}
            >
              Use different inputs
            </Button>
          </div>
        )}
        <div className="pg-pair">
          <ImageOptions
            variants={images}
            disabled={disabled}
            value={picture ?? {}}
            fixedSize={!!picture?.preserve_unmasked}
            onChange={(image) => update({ image })}
          />
        </div>
        {images.length ||
        photos.source ||
        photos.references.length ||
        inputs.files.length ? (
          <ImageInputsEditor
            value={photos}
            variants={images}
            capabilities={targets.capabilities}
            onChange={inputs.photosChanged}
            disabled={disabled}
            onReading={inputs.setReading}
            problem={error}
            setProblem={inputs.report}
            attachments={inputs.files}
            clearAttachments={() => void inputs.attach([])}
          />
        ) : (
          <small>
            {targets.pending
              ? "Checking supported image inputs…"
              : "Select an image model to see sizes, source editing and references."}
          </small>
        )}
      </section>
    );
  if (output === "video")
    return (
      <section className="pg-media">
        <h3>Create video</h3>
        <div className="pg-pair">
          {(!!ratios.length || video.aspect_ratio) && (
            <Field label="Video aspect ratio">
              {(props) => (
                <Select
                  {...props}
                  disabled={disabled}
                  value={video.aspect_ratio ?? ""}
                  onChange={(e) =>
                    update({
                      video: { aspect_ratio: e.target.value || undefined },
                    })
                  }
                >
                  <option value="">Automatic</option>
                  {ratios.map((v) => (
                    <option key={v}>{v}</option>
                  ))}
                </Select>
              )}
            </Field>
          )}
          {(!!durations.length || video.duration) && (
            <Field label="Video duration">
              {(props) => (
                <Select
                  {...props}
                  disabled={disabled}
                  value={video.duration ?? ""}
                  onChange={(e) =>
                    update({
                      video: {
                        ...video,
                        duration: Number(e.target.value) || undefined,
                      },
                    })
                  }
                >
                  <option value="">Automatic</option>
                  {durations.map((v) => (
                    <option key={v} value={v}>
                      {v} seconds
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          )}
        </div>
        <small>
          {videos.some((v) => v.video_backend === "openai_hosted") && (
            <>
              An OpenAI-hosted render uses a container without web access.
              Reasoning and code share up to{" "}
              {targets.capabilities?.max_output_tokens.toLocaleString()} output
              tokens. Model and container charges apply.{" "}
            </>
          )}
          Keep this page open until the MP4 is ready. Maximum file size is 12
          MiB.
        </small>
      </section>
    );
  if (mode(output) === "audio")
    return (
      <section className="pg-media">
        <Field label="Voice" hint="Enter a voice supported by this model.">
          {(props) => (
            <Input
              {...props}
              value={opts.voice}
              disabled={disabled}
              onChange={(e) => update({ voice: e.target.value })}
            />
          )}
        </Field>
      </section>
    );
  return null;
}

export function OutputControls({
  targets,
  opts,
  inputs,
  update,
  busy,
}: MediaProps) {
  const disabled = busy || inputs.reading;
  return (
    <>
      {opts.output !== "image" &&
        (!inputs.requiresPrompt || !!inputs.files.length) && (
          <Attachments
            disabled={disabled}
            files={inputs.files}
            setFiles={(files) => {
              void inputs.attach(files);
            }}
            error={inputs.report}
          />
        )}
      <Select
        aria-label="Output format"
        title="Output format"
        value={opts.output}
        disabled={disabled}
        onChange={(e) => {
          const output = e.currentTarget.value;
          inputs.report("");
          inputs.setExpected(undefined);
          update({ output });
        }}
      >
        <option value="auto">Automatic</option>
        <option value="text" disabled={!inputs.supports("text")}>
          Text only
        </option>
        <optgroup label="Media">
          {Object.entries(media).map(([value, label]) => (
            <option
              key={value}
              disabled={!inputs.supports(value)}
              value={value}
            >
              {label}
            </option>
          ))}
        </optgroup>
        <optgroup label="Documents">
          {Object.entries(documents).map(([value, label]) => (
            <option
              key={value}
              disabled={!inputs.supports(value)}
              value={value}
            >
              {label}
            </option>
          ))}
        </optgroup>
      </Select>
      {(inputs.hasSearch || opts.search) && (
        <Button
          variant="quiet"
          className="pg-search"
          disabled={disabled}
          aria-label="Web search"
          aria-pressed={opts.search}
          title="Web search"
          onClick={() => update({ search: !opts.search })}
        >
          <Icon icon={Globe} />
          <span>Search</span>
        </Button>
      )}
    </>
  );
}

export function Suggestions({
  inputs,
  opts,
  draft,
  update,
  busy,
}: MediaProps & { draft: string }) {
  const suggested = opts.output === "auto" && suggestedOutput(draft);
  if (!suggested || busy) return null;
  return (
    <div className="pg-notice">
      <span>
        Automatic can return text.{" "}
        {inputs.supports(suggested)
          ? "Choose a format to require a file."
          : "Choose a different target for this file."}
      </span>
      {inputs.supports(suggested) && (
        <Button onClick={() => update({ output: suggested })}>
          Use {media[suggested] ?? documents[suggested]}
        </Button>
      )}
      {suggested === "video" && (
        <Button onClick={() => update({ output: "text" })}>Text only</Button>
      )}
    </div>
  );
}
