import { useState } from "react";
import { draftRows } from "@/ui/draft-rows";
import { Checkbox } from "@/ui/molecules/fields";
import { Button } from "@/ui/atoms";
import type { TargetCapabilities, TargetVariant } from "@/lib/api/generated";
import { fileSize } from "./formats";
import {
  type ImageInputs,
  type Photo,
  sourceSize,
  orderedImages,
  maxPixels,
  loadPhoto,
  type Slot,
} from "./image-inputs";
import { ImagePicker } from "./image-picker";

function imageLimits(
  variants: TargetVariant[],
  capabilities?: TargetCapabilities,
) {
  const maxFiles = capabilities?.max_files ?? 6;
  const maxBytes = capabilities?.max_file_bytes ?? 5 * 1024 ** 2;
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
  const minEdge = variants.length
    ? Math.min(...variants.map((v) => v.image_min_edge ?? 1))
    : 1;
  const pixelLimit = Math.max(
    0,
    ...variants.map((v) => v.image_max_pixels ?? maxPixels),
  );
  const edit = variants.some((v) => v.image_editing);
  const refs = variants.some((v) => v.image_references);
  const masks = variants.some((v) => v.image_mask);
  return {
    edit,
    refs,
    masks,
    maxFiles,
    maxBytes,
    maxInputs,
    fileLimit,
    minEdge,
    pixelLimit,
  };
}

function ImageInputSummary({
  limits,
  count,
  bytes,
}: Readonly<{
  limits: ReturnType<typeof imageLimits>;
  count: number;
  bytes: number;
}>) {
  const {
    edit,
    refs,
    maxFiles,
    maxBytes,
    maxInputs,
    fileLimit,
    minEdge,
    pixelLimit,
  } = limits;
  return (
    <>
      <div className="job-image-heading">
        <strong>Image inputs</strong>
        <small aria-live="polite">
          {count} / {fileLimit} {fileLimit === 1 ? "file" : "files"} ·{" "}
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
        {minEdge > 1 && " Minimum " + minEdge + " px per side."}
        {pixelLimit > 0 &&
          pixelLimit < maxPixels &&
          " Up to " + pixelLimit.toLocaleString() + " pixels each."}
      </small>
    </>
  );
}

function withPhotos(
  value: ImageInputs,
  slot: Slot,
  added: Photo[],
  index?: number,
) {
  const next = { ...value, references: [...value.references] };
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
  return next;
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
}: Readonly<{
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
}>) {
  const [rows] = useState(draftRows);
  const { source, references, mask } = value;
  const limits = imageLimits(variants, capabilities);
  const { edit, refs, masks, maxFiles, maxBytes, maxInputs } = limits;
  const photos = orderedImages(value);
  const all = mask ? [...photos, mask] : photos;
  const bytes = all.reduce((total, photo) => total + photo.file.size, 0);
  const protect =
    source &&
    mask &&
    variants.some(
      (v) =>
        v.image_preserve_unmasked && v.image_sizes.includes(sourceSize(source)),
    );
  const full = all.length >= maxFiles;
  const inputsFull = full || photos.length >= maxInputs;
  const isPNG = source?.url.startsWith("data:image/png;");
  function update(next: ImageInputs) {
    setProblem("");
    onChange(next);
  }
  async function select(slot: Slot, files: File[], index?: number) {
    const previousReference = index == null ? undefined : references[index];
    const replaced = slot === "references" ? previousReference : value[slot];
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
      update(withPhotos(value, slot, added, index));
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
    <fieldset className="job-images wide" aria-label="Image inputs">
      <ImageInputSummary limits={limits} count={all.length} bytes={bytes} />
      {!!all.length && (
        <div className="job-previews">
          {source && (
            <ImagePicker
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
            <ImagePicker
              key={rows.key(photo)}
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
            <ImagePicker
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
            <ImagePicker
              slot="source"
              label="Source image"
              select={(files) => select("source", files)}
              disabled={disabled || inputsFull}
            />
          )}
          {refs && (
            <ImagePicker
              slot="references"
              label="Reference images"
              select={(files) => select("references", files)}
              disabled={disabled || inputsFull}
            />
          )}
          {masks && source && !mask && (
            <ImagePicker
              slot="mask"
              label="Edit mask"
              select={(files) => select("mask", files)}
              disabled={disabled || full || !isPNG}
            />
          )}
        </div>
      )}
      {source && <small>{maskHint(masks, !!isPNG, !!mask)}</small>}
      {mask && source && masks && (
        <>
          <Checkbox
            checked={!!value.preserve}
            disabled={disabled || (!protect && !value.preserve)}
            onChange={(event) =>
              update({ ...value, preserve: event.target.checked })
            }
          >
            Keep unmasked pixels unchanged
          </Checkbox>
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
    </fieldset>
  );
}

function maskHint(masks: boolean, isPNG: boolean, hasMask: boolean) {
  if (!masks) return "Masks are unavailable for this target.";
  if (!isPNG) return "Use a PNG source to add an edit mask.";
  if (!hasMask)
    return "Optional mask · Upload a PNG matching the source dimensions. Make the edit area fully transparent.";
  return "Transparent areas guide the edit. Without pixel protection, the model may also change other areas.";
}
