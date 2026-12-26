import { useState } from "react";
import { createRoot } from "react-dom/client";
import { Attachments } from "@/features/media/attachments";
import { ImageInputsEditor } from "@/features/media/image-inputs-editor";
import {
  type ImageInputs,
  imageRequest,
  orderedImages,
  imageConflict,
} from "@/features/media/image-inputs";
import { compatible } from "@/features/media/formats";
import type { TargetVariant, TargetCapabilities } from "@/lib/api/generated";

const editor: TargetVariant = {
  image_backend: "openai_images",
  image_editing: true,
  image_references: true,
  image_mask: true,
  image_preserve_unmasked: true,
  image_sizes: ["4x4"],
  image_qualities: [],
  image_min_edge: 2,
  image_max_pixels: 64,
  image_max_inputs: 3,
  audio_formats: [],
  input_modalities: ["image", "text"],
  output_modalities: ["image"],
  parameters: [],
  reasoning_efforts: null,
  video_aspect_ratios: [],
  video_backend: null,
  video_durations: [],
  web_search: false,
};
const sourceOnly: TargetVariant = {
  ...editor,
  image_references: false,
  image_mask: false,
  image_max_inputs: 1,
};
const choices: Record<string, TargetVariant[]> = {
  defaults: [
    {
      ...editor,
      image_max_inputs: undefined,
      image_min_edge: undefined,
      image_max_pixels: undefined,
    },
  ],
  editor: [editor],
  source: [sourceOnly],
  references: [{ ...editor, image_editing: false, image_mask: false }],
  generation: [{ ...sourceOnly, image_editing: false, image_max_inputs: 0 }],
  unavailable: [],
};

function Fixture() {
  const [mode, setMode] = useState("editor");
  const [files, setFiles] = useState<File[]>([]);
  const [images, setImages] = useState<ImageInputs>({ references: [] });
  const [reading, setReading] = useState(false);
  const [problem, setProblem] = useState("");
  const [error, setError] = useState("");
  const variants = choices[mode];
  const capabilities: TargetCapabilities = {
    variants,
    is_alias: false,
    max_output_tokens: 100,
    max_files: 4,
    max_file_bytes: 2048,
  };
  const photos = orderedImages(images);
  const ready = compatible(
    variants,
    photos.map((photo) => photo.file),
    "image",
    false,
    undefined,
    imageRequest(images, {}),
    photos,
  );
  return (
    <>
      <label>
        <span>Target</span>
        <select value={mode} onChange={(event) => setMode(event.target.value)}>
          {Object.keys(choices).map((value) => (
            <option key={value}>{value}</option>
          ))}
        </select>
      </label>
      <Attachments
        files={files}
        setFiles={(next) => {
          setFiles(next);
          setError("");
        }}
        error={setError}
        disabled={reading}
      />
      {error && <div role="alert">{error}</div>}
      <ImageInputsEditor
        value={images}
        onChange={setImages}
        capabilities={mode === "defaults" ? undefined : capabilities}
        variants={variants}
        disabled={reading}
        onReading={setReading}
        problem={problem}
        setProblem={setProblem}
        attachments={files}
        clearAttachments={() => setFiles([])}
      />
      <output>{ready ? "Ready" : imageConflict(variants, images)}</output>
    </>
  );
}

const root = document.getElementById("root");
if (root) createRoot(root).render(<Fixture />);
