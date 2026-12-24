import type { TargetVariant } from "@/lib/api/generated";
import type { ImageSettings, ImageRequest } from "./formats";

export type Photo = { file: File; url: string; width: number; height: number };

export type ImageInputs = {
  source?: Photo;
  references: Photo[];
  mask?: Photo;
  preserve?: boolean;
};

export function sourceSize(source: Photo) {
  return source.width + "x" + source.height;
}

export function imageRequest(
  inputs: ImageInputs,
  options: ImageSettings,
): ImageRequest {
  const request: ImageRequest = { ...options };
  if (inputs.source) request.action = "edit";
  else if (inputs.references.length) request.action = "generate";
  if (inputs.mask) request.mask = inputs.mask.url;
  if (inputs.mask && inputs.source && inputs.preserve) {
    request.preserve_unmasked = true;
    request.size = sourceSize(inputs.source);
    request.aspect_ratio = undefined;
  }
  return request;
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

export const maxPixels = 32 * 1024 ** 2;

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
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.codePointAt(i)!;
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

function matchesHeader(mime: string, header: string) {
  if (mime === "image/png") return header.startsWith("\x89PNG\r\n\x1a\n");
  if (mime === "image/jpeg") return header.startsWith("\xff\xd8\xff");
  return header.startsWith("RIFF") && header.slice(8, 12) === "WEBP";
}

function photoType(file: File, mask: boolean) {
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
  return mime;
}

function validatePng(bytes: Uint8Array<ArrayBuffer>) {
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

async function validateHeader(file: File, mime: string, mask: boolean) {
  const bytes = new Uint8Array(
    await (mime === "image/png" ? file : file.slice(0, 32)).arrayBuffer(),
  );
  const header = String.fromCodePoint(...bytes.subarray(0, 32));
  const matches = matchesHeader(mime, header);
  if (!matches) throw new Error(file.name + " does not match its image type.");
  if (mime === "image/png" && bytes.length >= 33) {
    validatePng(bytes);
  }
  if (mime === "image/webp" && header.slice(12, 16) === "VP8X" && bytes[20] & 2)
    throw new Error("Use a still WebP. Animated images are unsupported.");
  if (mask && ![4, 6].includes(bytes[25]))
    throw new Error(
      "Export the mask as a PNG with an alpha channel. Make the edit area transparent.",
    );
}

export async function loadPhoto(file: File, mask: boolean): Promise<Photo> {
  const mime = photoType(file, mask);
  await validateHeader(file, mime, mask);
  const url = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") resolve(reader.result);
      else reject(new Error("Couldn’t read " + file.name));
    };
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

export type Slot = "source" | "mask" | "references";
