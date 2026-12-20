import { useRef } from "react";
import { ImagePlus, RefreshCw, X } from "lucide-react";
import { Button, Icon, IconButton, Image, Input, Label } from "@/ui/atoms";
import type { TargetCapabilities, TargetVariant } from "@/lib/api/generated";
import { fileSize, type ImageSettings, type ImageRequest } from "./attachments";

export type Photo = { file: File; url: string; width: number; height: number };
export type ImageInputs = {
  source?: Photo;
  references: Photo[];
  mask?: Photo;
  preserve?: boolean;
};

function sourceSize(source: Photo) {
  return source.width + "x" + source.height;
}

export function imageRequest(
  inputs: ImageInputs,
  options: ImageSettings,
): ImageRequest {
  return {
    ...options,
    ...(inputs.source
      ? { action: "edit" }
      : inputs.references.length
        ? { action: "generate" }
        : {}),
    ...(inputs.mask ? { mask: inputs.mask.url } : {}),
    ...(inputs.mask && inputs.source && inputs.preserve
      ? {
          preserve_unmasked: true,
          size: sourceSize(inputs.source),
          aspect_ratio: undefined,
        }
      : {}),
  };
}

export function orderedImages({ source, references }: ImageInputs) {
  return source ? [source, ...references] : references;
}

export function imageConflict(variants: TargetVariant[], inputs: ImageInputs) {
  if (inputs.source && !variants.some((v) => v.image_editing))
    return "This target cannot edit a source image. Choose another model or alias, or remove the source.";
  if (inputs.references.length && !variants.some((v) => v.image_references))
    return "This target cannot use reference images. Choose another model or alias, or remove the references.";
  if (inputs.mask && !variants.some((v) => v.image_mask))
    return "This target cannot use a mask. Choose a model with masked editing or remove the mask.";
  const photos = orderedImages(inputs);
  if (
    variants.length &&
    variants.every((v) => (v.image_min_inputs ?? 0) > photos.length)
  )
    return "This target needs an input image. Add an image or choose a different target.";
  if (
    variants.length &&
    variants.every((v) => (v.image_max_inputs ?? 6) < photos.length)
  )
    return "Too many images for this target. Remove a reference or choose another target.";
  if (
    variants.length &&
    variants.every((v) =>
      photos.some(
        (p) =>
          Math.min(p.width, p.height) < (v.image_min_edge ?? 1) ||
          p.width * p.height > (v.image_max_pixels ?? maxPixels),
      ),
    )
  )
    return "An input image falls outside this model’s dimensions. Resize it or choose another target.";
  return "No single model supports these images and settings together. Change the options or choose another target.";
}

const types: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  webp: "image/webp",
};
const maxPixels = 32 * 1024 ** 2;

export async function savedPhoto(filename: string, url: string) {
  // Decode a signed-in response locally. Never request a URL supplied by a model.
  const data = /^data:(image\/(?:png|jpeg|webp));base64,/.exec(url);
  if (!data) throw new Error("Choose a still PNG, JPEG or WebP result.");
  const raw = atob(url.slice(data[0].length));
  if (raw.length > 5 * 1024 ** 2)
    throw new Error(
      "This result exceeds 5 MiB. Download a smaller copy before editing.",
    );
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  return loadPhoto(new File([bytes], filename, { type: data[1] }), false);
}

function hasTransparentArea(image: HTMLImageElement) {
  // Read a strip at a time so a full-resolution mask needs no second full-size buffer.
  const canvas = document.createElement("canvas");
  const width = (canvas.width = Math.min(2048, image.naturalWidth));
  canvas.height = 128;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  if (!ctx) throw new Error("Couldn’t inspect this mask. Try another browser.");
  for (let y = 0; y < image.naturalHeight; y += canvas.height) {
    for (let x = 0; x < image.naturalWidth; x += width) {
      const w = Math.min(width, image.naturalWidth - x);
      const h = Math.min(canvas.height, image.naturalHeight - y);
      ctx.clearRect(0, 0, w, h);
      ctx.drawImage(image, x, y, w, h, 0, 0, w, h);
      const { data } = ctx.getImageData(0, 0, w, h);
      for (let i = 3; i < data.length; i += 4) if (data[i] === 0) return true;
    }
  }
  return false;
}

async function loadPhoto(file: File, mask: boolean): Promise<Photo> {
  const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
  const mime =
    Object.hasOwn(types, ext) && file.name.includes(".") ? types[ext] : "";
  if (
    !file.size ||
    !mime ||
    (file.type && file.type !== mime) ||
    (mask && mime !== "image/png")
  )
    throw new Error(
      mask
        ? "Use a PNG mask with a transparent edit area."
        : "Choose a still PNG, JPEG or WebP image.",
    );
  if (
    file.name.length > 120 ||
    file.name.trim() !== file.name ||
    file.name.startsWith(".") ||
    /[\\/:*?"<>|\x00-\x1f]/.test(file.name)
  )
    throw new Error("Use a simple filename up to 120 characters.");
  const bytes = new Uint8Array(
    await (mime === "image/png" ? file : file.slice(0, 32)).arrayBuffer(),
  );
  const header = String.fromCharCode(...bytes.subarray(0, 32));
  const matches =
    mime === "image/png"
      ? header.startsWith("\x89PNG\r\n\x1a\n")
      : mime === "image/jpeg"
        ? header.startsWith("\xff\xd8\xff")
        : header.startsWith("RIFF") && header.slice(8, 12) === "WEBP";
  if (!matches) throw new Error(file.name + " does not match its image type.");
  if (mime === "image/png" && bytes.length >= 33) {
    const png = new DataView(bytes.buffer);
    if (png.getUint32(16) * png.getUint32(20) > maxPixels)
      throw new Error("Use an image of at most 33,554,432 pixels.");
    // APNG has an animation-control chunk before the first image data.
    for (let i = 8; i + 12 <= bytes.length; i += 12 + png.getUint32(i)) {
      const chunk = png.getUint32(i + 4);
      if (chunk === 0x49444154) break; // IDAT
      if (chunk === 0x6163544c) {
        // acTL
        throw new Error("Use a still PNG. Animated images are unsupported.");
      }
    }
  }
  if (mime === "image/webp" && header.slice(12, 16) === "VP8X" && bytes[20] & 2)
    throw new Error("Use a still WebP. Animated images are unsupported.");
  if (mask && ![4, 6].includes(bytes[25]))
    throw new Error(
      "Export the mask as a PNG with an alpha channel. Make the edit area transparent.",
    );
  const url = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = reader.onabort = () =>
      reject(
        new Error("Couldn’t read " + file.name + ". Choose the image again."),
      );
    reader.readAsDataURL(file.slice(0, file.size, mime));
  });
  const preview = new window.Image();
  preview.src = url;
  try {
    await preview.decode();
  } catch {
    throw new Error(
      "Couldn’t open " + file.name + ". Check the file and try again.",
    );
  }
  const { naturalWidth: width, naturalHeight: height } = preview;
  if (!width || !height || width * height > maxPixels)
    throw new Error("Use an image of at most 33,554,432 pixels.");
  if (mask && !hasTransparentArea(preview))
    throw new Error("Make the edit area fully transparent in the PNG mask.");
  return { file, url, width, height };
}

type Slot = "source" | "mask" | "references";
type PickerProps = {
  label: string;
  slot: Slot;
  disabled: boolean;
  select: (files: File[]) => void;
  photo?: Photo;
  remove?: () => void;
  removeMask?: boolean;
};

function Picker({
  label,
  slot,
  photo,
  disabled,
  select,
  remove,
  removeMask,
}: PickerProps) {
  const input = useRef<HTMLInputElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const pick = () => input.current?.click();
  return (
    <div className={photo ? "job-photo" : "job-picker"}>
      <Input
        hidden
        type="file"
        aria-label={"Choose " + label.toLowerCase()}
        ref={input}
        disabled={disabled}
        multiple={!photo && slot === "references"}
        accept={
          slot === "mask" ? "image/png" : "image/png,image/jpeg,image/webp"
        }
        onChange={(event) => {
          const files = Array.from(event.currentTarget.files ?? []);
          event.currentTarget.value = "";
          if (files.length) select(files);
        }}
      />
      {photo ? (
        <>
          <Button
            type="button"
            className="photo-zoom"
            aria-label={"Preview " + label.toLowerCase()}
            aria-haspopup="dialog"
            onClick={() => dialog.current?.showModal()}
          >
            <Image src={photo.url} alt={label + " preview"} />
          </Button>
          <dialog ref={dialog} className="photo-dialog" aria-label={label}>
            <div className="dialog-heading">
              <h2>{label}</h2>
              <IconButton
                icon={X}
                label="Close preview"
                onClick={() => dialog.current?.close()}
              />
            </div>
            <Image src={photo.url} alt={photo.file.name} />
          </dialog>
          <div>
            <strong>{label}</strong>
            <span title={photo.file.name}>{photo.file.name}</span>
            <small>
              {photo.width} × {photo.height} · {fileSize(photo.file.size)}
            </small>
          </div>
          <div className="job-actions">
            <IconButton
              variant="quiet"
              disabled={disabled}
              icon={RefreshCw}
              label={"Replace " + label.toLowerCase()}
              onClick={pick}
            />
            <IconButton
              variant="quiet"
              disabled={disabled}
              icon={X}
              label={
                "Remove " +
                label.toLowerCase() +
                (removeMask ? " and mask" : "")
              }
              onClick={remove}
            />
          </div>
        </>
      ) : (
        <Button type="button" disabled={disabled} onClick={pick}>
          <Icon icon={ImagePlus} />
          Add {label.toLowerCase()}
        </Button>
      )}
    </div>
  );
}

export function ImageInputsEditor({
  value,
  onChange,
  capabilities,
  variants,
  disabled,
  onReading,
  problem,
  setProblem,
  attachments,
  clearAttachments,
}: {
  value: ImageInputs;
  onChange: (images: ImageInputs) => void;
  capabilities?: TargetCapabilities;
  variants: TargetVariant[];
  disabled: boolean;
  onReading: (loading: boolean) => void;
  problem: string;
  setProblem: (message: string) => void;
  attachments: File[];
  clearAttachments: () => void;
}) {
  const { source, references, mask } = value;
  const maxFiles = capabilities?.max_files ?? 6;
  const maxBytes = capabilities?.max_file_bytes ?? 5 * 1024 ** 2;
  const all = [...orderedImages(value), ...(mask ? [mask] : [])];
  const bytes = all.reduce((total, photo) => total + photo.file.size, 0);
  const edit = variants.some((v) => v.image_editing);
  const refs = variants.some((v) => v.image_references);
  const masks = variants.some((v) => v.image_mask);
  const protect =
    source &&
    mask &&
    variants.some(
      (v) =>
        v.image_preserve_unmasked && v.image_sizes.includes(sourceSize(source)),
    );
  const maxInputs = Math.max(
    0,
    ...variants.map((v) => v.image_max_inputs ?? maxFiles),
  );
  const fileLimit = variants.length
    ? Math.min(
        maxFiles,
        Math.max(
          ...variants.map(
            (v) => (v.image_max_inputs ?? maxFiles) + Number(!!v.image_mask),
          ),
        ),
      )
    : maxFiles;
  const minEdge = Math.min(...variants.map((v) => v.image_min_edge ?? 1));
  const pixelLimit = Math.max(
    0,
    ...variants.map((v) => v.image_max_pixels ?? maxPixels),
  );
  const full = all.length >= maxFiles;
  const inputsFull = full || orderedImages(value).length >= maxInputs;
  const isPNG = source?.url.startsWith("data:image/png;");
  function update(next: ImageInputs) {
    setProblem("");
    onChange(next);
  }
  async function select(slot: Slot, files: File[], index?: number) {
    const replaced =
      slot === "references"
        ? index == null
          ? undefined
          : references[index]
        : value[slot];
    const size =
      bytes -
      (replaced?.file.size ?? 0) +
      files.reduce((n, f) => n + f.size, 0);
    if (
      size > maxBytes ||
      all.length - Number(!!replaced) + files.length > maxFiles
    ) {
      setProblem(
        "Use up to " +
          maxFiles +
          " files totaling " +
          fileSize(maxBytes) +
          ", including the mask.",
      );
      return;
    }
    onReading(true);
    try {
      const added = [];
      for (const file of files)
        added.push(await loadPhoto(file, slot === "mask"));
      const next = { ...value, references: [...references] };
      if (slot === "references") {
        if (index == null) next.references.push(...added);
        else next.references[index] = added[0];
      } else {
        next[slot] = added[0];
        if (slot === "source") next.references.push(...added.slice(1));
      }
      if (next.mask && next.source) {
        if (!next.source.url.startsWith("data:image/png;"))
          throw new Error(
            "Use a PNG source for masked edits or remove the mask first.",
          );
        if (
          next.mask.width !== next.source.width ||
          next.mask.height !== next.source.height
        )
          throw new Error(
            "The mask and source must have the same pixel dimensions. Remove the mask before changing the source size.",
          );
      }
      update(next);
      if (files === attachments) clearAttachments();
    } catch (err) {
      setProblem(
        err instanceof Error
          ? err.message
          : "Couldn’t read this image. Choose another file.",
      );
    } finally {
      onReading(false);
    }
  }

  if (!variants.length && !all.length && !problem) return null;
  if (!edit && !refs && !all.length && !problem)
    return (
      <small className="wide">
        This target generates images from text only. Choose another target to
        upload a source or references.
      </small>
    );
  return (
    <div className="job-images wide" role="group" aria-label="Image inputs">
      <div className="job-image-heading">
        <strong>Image inputs</strong>
        <small aria-live="polite">
          {all.length} / {fileLimit} {fileLimit === 1 ? "file" : "files"} ·{" "}
          {fileSize(bytes)} / {fileSize(maxBytes)}
        </small>
      </div>
      <small>
        {edit
          ? "Add a source to edit it. "
          : "This target cannot edit a source. "}
        {refs
          ? "Without a source, references guide a new image. "
          : "References are unavailable for this target. "}
        Still PNG, JPEG or WebP.
        {maxInputs > 0 &&
          maxInputs < maxFiles &&
          " Up to " +
            maxInputs +
            (maxInputs === 1 ? " input image." : " input images.")}
        {variants.length > 0 &&
          minEdge > 1 &&
          " Minimum " + minEdge + " px per side."}
        {pixelLimit > 0 &&
          pixelLimit < maxPixels &&
          " Up to " + pixelLimit.toLocaleString() + " pixels each."}
      </small>
      {!!all.length && (
        <div className="job-previews">
          {source && (
            <Picker
              slot="source"
              label="Source image"
              photo={source}
              select={(files) => select("source", files)}
              disabled={disabled}
              removeMask={!!mask}
              remove={() => update({ references })}
            />
          )}
          {references.map((photo, i) => (
            <Picker
              key={i}
              slot="references"
              label={"Reference " + (i + 1)}
              photo={photo}
              select={(files) => select("references", files, i)}
              disabled={disabled}
              remove={() =>
                update({
                  ...value,
                  references: references.filter((_, j) => j !== i),
                })
              }
            />
          ))}
          {mask && (
            <Picker
              slot="mask"
              label="Edit mask"
              photo={mask}
              disabled={disabled}
              select={(files) => select("mask", files)}
              remove={() => update({ source, references })}
            />
          )}
        </div>
      )}
      {attachments.length ? (
        <div className="job-actions">
          {edit && !source && (refs || attachments.length === 1) && (
            <Button
              type="button"
              disabled={disabled}
              onClick={() => select("source", attachments)}
            >
              Use first attachment as source
              {attachments.length > 1 ? " and others as references" : ""}
            </Button>
          )}
          {refs && (
            <Button
              type="button"
              disabled={disabled}
              onClick={() => select("references", attachments)}
            >
              Use attachments as references
            </Button>
          )}
        </div>
      ) : (
        <div className="job-actions">
          {edit && !source && (
            <Picker
              slot="source"
              label="Source image"
              select={(files) => select("source", files)}
              disabled={disabled || inputsFull}
            />
          )}
          {refs && (
            <Picker
              slot="references"
              label="Reference images"
              select={(files) => select("references", files)}
              disabled={disabled || inputsFull}
            />
          )}
          {masks && source && !mask && (
            <Picker
              slot="mask"
              label="Edit mask"
              select={(files) => select("mask", files)}
              disabled={disabled || full || !isPNG}
            />
          )}
        </div>
      )}
      {source && (
        <small>
          {!masks
            ? "Masks are unavailable for this target."
            : !isPNG
              ? "Use a PNG source to add an edit mask."
              : !mask
                ? "Optional mask · Upload a PNG matching the source dimensions. Make the edit area fully transparent."
                : "Transparent areas guide the edit. Without pixel protection, the model may also change other areas."}
        </small>
      )}
      {mask && source && masks && (
        <>
          <Label className="check">
            <Input
              type="checkbox"
              checked={!!value.preserve}
              disabled={disabled || (!protect && !value.preserve)}
              onChange={(event) =>
                update({ ...value, preserve: event.target.checked })
              }
            />
            Keep unmasked pixels unchanged
          </Label>
          <small>
            {protect
              ? "Uses the source size (" +
                source.width +
                " × " +
                source.height +
                "). The gateway restores the original under opaque mask pixels. On a solid background it also fills transparent output with the surrounding color."
              : "Pixel protection requires a target that supports the source dimensions as an output size."}
          </small>
        </>
      )}
      {problem && (
        <div className="job-actions">
          <div role="alert">{problem}</div>
          <Button type="button" variant="quiet" onClick={() => setProblem("")}>
            Keep current selection
          </Button>
        </div>
      )}
    </div>
  );
}
