import { Input } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Field } from "@/ui/molecules/fields";
import { mode } from "@/features/media/formats";
import { ImageOptions } from "@/features/media/image-options";
import { ImageInputsEditor } from "@/features/media/image-inputs-editor";
import type { MediaProps } from "./inputs";

export function FileSettings({
  targets,
  opts,
  inputs,
  update,
  busy,
}: Readonly<MediaProps>) {
  const { output, video } = opts;
  const { images, videos, photos, picture, error, reading } = inputs;
  const disabled = busy || reading;
  const ratios = [...new Set(videos.flatMap((v) => v.video_aspect_ratios))];
  function durationsFor(ratio?: string) {
    return videos
      .filter((v) => !ratio || v.video_aspect_ratios.includes(ratio))
      .flatMap((v) => v.video_durations);
  }
  const durations = [...new Set(durationsFor(video.aspect_ratio))].sort(
    (a, b) => a - b,
  );
  function setRatio(ratio: string) {
    const { duration } = video;
    update({
      video: {
        aspect_ratio: ratio || undefined,
        duration:
          duration && durationsFor(ratio).includes(duration)
            ? duration
            : undefined,
      },
    });
  }
  if (output === "image")
    return (
      <section className="pg-media">
        <h3>{photos.source ? "Edit image" : "Create image"}</h3>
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
            onChange={inputs.setPhotos}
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
                  onChange={(e) => setRatio(e.target.value)}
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
