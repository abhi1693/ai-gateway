import { useState } from "react";
import {
  compatible,
  mode,
  outputSettings,
  readFile,
} from "@/features/media/formats";
import {
  imageConflict,
  imageRequest,
  orderedImages,
  type ImageInputs,
  type Photo,
} from "@/features/media/image-inputs";
import type { Options, Part } from "@/features/playground/model";
import type { Targets } from "@/features/playground/targets";

export type UpdateOptions = (patch: Partial<Options>) => void;

export function useInputs(targets: Targets, opts: Options, initial?: Photo) {
  const [files, setFiles] = useState<File[]>([]);
  const [parts, setParts] = useState<Part[]>([]);
  const [photos, setPhotos] = useState<ImageInputs>({
    source: initial,
    references: [],
  });
  const [reading, setReading] = useState(false);
  const [error, setError] = useState("");
  const { output, video, voice } = opts;
  const search = !opts.responses && opts.search;
  const isImage = output === "image";
  const isVideo = output === "video";
  const variants = targets.variants;
  const images = variants.filter((v) => v.output_modalities?.includes("image"));
  const videos = variants.filter((v) => v.output_modalities?.includes("video"));
  const picture = isImage ? imageRequest(photos, opts.image) : undefined;
  const ordered = orderedImages(photos);
  const inputs = isImage ? ordered.map((photo) => photo.file) : files;
  const videoMode = isVideo ? video : undefined;
  const hasSearch = variants.some((v) => v.web_search);
  const external = variants.filter((v) =>
    v.search_providers?.includes("searxng"),
  );
  const automatic =
    variants.length > 0 && variants.every((v) => v.automatic_search);
  const nativeSearch = variants.some(
    (v) =>
      v.web_search &&
      (!v.search_providers?.length || v.search_providers.includes("provider")),
  );
  const useSearxng =
    automatic ||
    (search &&
      (opts.searchEngine === "searxng" || (hasSearch && !nativeSearch)));
  const needsQuery =
    useSearxng &&
    external.length > 0 &&
    external.every((v) => v.require_search_query);
  const supports = (format: string) =>
    !targets.ready ||
    (format === "image"
      ? !!images.length
      : compatible(variants, [], format, false));
  const requiresPrompt =
    (isImage && (!!ordered.length || images.every((v) => !!v.image_backend))) ||
    (isVideo && videos.every((v) => !!v.video_backend));
  function searchConflict() {
    if (useSearxng && !external.length)
      return "The selected search service is unavailable. Turn off search or choose another target.";
    if (needsQuery)
      return "This alias requires an explicit search query in the JSON request.";
    if (search && !hasSearch)
      return "Web search is unavailable for this target. Turn it off or choose another target.";
    return "";
  }
  function inputConflict() {
    if (!targets.ready) return "";
    const searchError = searchConflict();
    if (searchError) return searchError;
    if (isImage && files.length)
      return "Remove other attachments before working with images.";
    if (!isImage && (ordered.length || photos.mask))
      return "Remove your image inputs or switch back to Image.";
    if (mode(output) === "audio" && !voice.trim())
      return "Enter a voice for audio output.";
    if (
      compatible(
        useSearxng ? external : variants,
        inputs,
        output,
        search,
        videoMode,
        picture,
        ordered,
      )
    )
      return "";
    if (isImage && images.length) return imageConflict(images, photos);
    if (!supports(output))
      return "This target cannot return the selected format. Choose another output or target.";
    return "These files and options are unavailable together. Change the settings or target.";
  }
  const conflict = inputConflict();
  function reset(source?: Photo) {
    setError("");
    setFiles([]);
    setParts([]);
    setPhotos({ references: [], source });
  }
  async function attach(next: File[]) {
    setError("");
    setReading(true);
    try {
      const data = await Promise.all(next.map(readFile));
      setParts(data);
      setFiles(next);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setReading(false);
    }
  }
  return {
    files,
    attach,
    error,
    report: setError,
    photos,
    setPhotos,
    reset,
    reading,
    setReading,
    images,
    videos,
    picture,
    hasSearch,
    automatic,
    nativeSearch,
    useSearxng,
    hasSearxng: !!external.length,
    supports,
    requiresPrompt,
    conflict,
    ready: !reading && !error && !conflict,
    settings: outputSettings(output, voice, videoMode, picture),
    parts: isImage
      ? ordered.map((p) => ({
          type: "file",
          file: { filename: p.file.name, file_data: p.url },
        }))
      : parts,
  };
}

export type MediaProps = {
  inputs: ReturnType<typeof useInputs>;
  opts: Options;
  update: UpdateOptions;
  busy: boolean;
  targets: Targets;
};
