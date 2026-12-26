import assert from "node:assert/strict";
import test from "node:test";
import {
  dimensions,
  sizeFieldLabel,
  sizeOption,
} from "../src/features/media/dimensions.ts";
import {
  mode,
  compatible,
  outputSettings,
  lastPrompt,
  suggestedOutput,
  fileSize,
} from "../src/features/media/formats.ts";
import {
  imageRequest,
  imageConflict,
  orderedImages,
  loadPhoto,
  savedPhoto,
} from "../src/features/media/image-inputs.ts";
import { artifacts } from "../src/features/media/result.ts";

test("image settings distinguish dimensions from ratios and automatic sizing", () => {
  assert.equal(dimensions("1:1"), "Aspect ratio · 1:1");
  assert.equal(dimensions("512x512"), "Square · 512 × 512");
  assert.equal(dimensions("1280x720"), "Landscape · 1280 × 720");
  assert.equal(dimensions("720x1280"), "Portrait · 720 × 1280");
  assert.equal(sizeFieldLabel([], "4:3"), "Image aspect ratio");
  assert.equal(sizeFieldLabel([]), "Image size");
  assert.equal(sizeFieldLabel(["1:1", "4:3"]), "Image aspect ratio");
  assert.equal(sizeFieldLabel(["512x512"]), "Image size");
  assert.equal(
    sizeFieldLabel(["512x512", "4:3"]),
    "Image size or aspect ratio",
  );
  assert.deepEqual(sizeOption(""), {});
  assert.deepEqual(sizeOption("4:3"), { aspect_ratio: "4:3" });
  assert.deepEqual(sizeOption("512x512"), { size: "512x512" });
});

test("preserved mask edits use source dimensions without changing saved preferences", () => {
  const source = { width: 800, height: 600 };
  const options = { aspect_ratio: "1:1" };
  const mask = { url: "mask" };
  assert.deepEqual(imageRequest({ references: [] }, options), options);
  assert.equal(
    imageRequest({ references: [source] }, options).action,
    "generate",
  );
  assert.deepEqual(
    imageRequest(
      { source, references: [source], mask, preserve: true },
      options,
    ),
    {
      size: "800x600",
      aspect_ratio: undefined,
      action: "edit",
      mask: "mask",
      preserve_unmasked: true,
    },
  );
  assert.deepEqual(options, { aspect_ratio: "1:1" });
});

test("image validation rejects mismatches, invalid filenames and animated uploads before decoding", async () => {
  for (const ext of ["png", "jpg", "webp"]) {
    await assert.rejects(
      loadPhoto(new File(["bad"], "photo." + ext), false),
      /does not match/,
    );
  }
  await assert.rejects(loadPhoto(new File(["bad"], "a.jpg"), true), /PNG mask/);
  await assert.rejects(
    loadPhoto(new File(["bad"], ".a.png"), false),
    /simple filename/,
  );
  await assert.rejects(
    savedPhoto("file.png", "https://example.com/file.png"),
    /still PNG/,
  );
  await assert.rejects(
    savedPhoto("file.png", "data:image/png;base64,YWJj"),
    /does not match/,
  );
  const png = Buffer.alloc(40);
  png.write("89504e470d0a1a0a", "hex");
  png.write("acTL", 12);
  await assert.rejects(
    loadPhoto(new File([png], "motion.png"), false),
    /still PNG/,
  );
  const webp = Buffer.from("RIFF0000WEBPVP8X0000\x02");
  await assert.rejects(
    loadPhoto(new File([webp], "motion.webp"), false),
    /still WebP/,
  );
});

test("download links require a matching inline image signature", () => {
  const urls = [
    "png;base64,iVBORw0KGgo",
    "gif;base64,R0lGOD",
    "jpeg;base64,/9j/",
    "webp;base64,UklGR",
    "png;base64,R0lGOD",
    "svg+xml;base64,AAAA",
  ].map((x) => "data:image/" + x);
  urls.push("https://example.com/image.png");
  const images = urls.map((url) => ({ type: "image_url", image_url: { url } }));
  const files = artifacts("123456789", { images });
  assert.deepEqual(
    files.map((f) => f.ext),
    ["png", "gif", "jpg", "webp"],
  );
  assert.equal(files[0].filename, "ai-gateway-12345678-1.png");
});

test("only registered media types switch output modes", () => {
  for (const type of ["mp3", "wav"]) assert.equal(mode(type), "audio");
  for (const type of ["image", "video"]) assert.equal(mode(type), type);
  for (const type of ["pdf", "constructor", "toString", ""])
    assert.equal(mode(type), "text");
});

test("suggestions use the first named format and ignore planning prompts", () => {
  const prompt = lastPrompt([
    { role: "user", content: "create a CSV from this image" },
    { role: "assistant", content: "ok" },
  ]);
  assert.equal(suggestedOutput(prompt), "csv");
  assert.equal(suggestedOutput("Create a video script"), "");
  assert.equal(suggestedOutput("Is this a PDF?"), "");
  assert.equal(suggestedOutput("Create a new one"), "");
  for (const [word, format] of Object.entries({
    videos: "video",
    "voice-over": "wav",
    MP3: "mp3",
    illustration: "image",
    "Word document": "docx",
    spreadsheet: "xlsx",
    pdf: "pdf",
    TSV: "tsv",
  }))
    assert.equal(suggestedOutput("Generate a " + word), format);
});

test("one target must satisfy the full image request", () => {
  const file = new File(["abc"], "file.PNG");
  const source = { width: 16, height: 16 };
  const target = {
    image_editing: true,
    image_sizes: ["16x16"],
    input_modalities: ["image"],
    output_modalities: ["image"],
  };
  const request = { action: "edit", size: "16x16" };
  const supports = (variants) =>
    compatible(variants, [file], "image", false, undefined, request, [source]);
  assert.equal(supports([target]), true);
  assert.equal(
    supports([
      { ...target, image_editing: false },
      { ...target, image_sizes: [] },
    ]),
    false,
  );
  assert.equal(supports([]), false);
  const inputs = { source, references: [] };
  assert.deepEqual(orderedImages(inputs), [source]);
  assert.match(imageConflict([], inputs), /cannot edit/);
  assert.match(
    imageConflict([target], { ...inputs, references: [source] }),
    /reference images/,
  );
  assert.match(
    imageConflict([target], { ...inputs, mask: source }),
    /cannot use a mask/,
  );
  assert.match(
    imageConflict([{ ...target, image_min_inputs: 2 }], inputs),
    /needs an input/,
  );
  assert.match(
    imageConflict([{ ...target, image_max_inputs: 0 }], inputs),
    /Too many/,
  );
  assert.match(
    imageConflict([{ ...target, image_min_edge: 32 }], inputs),
    /dimensions/,
  );
  assert.match(imageConflict([target], inputs), /No single model/);
});

test("automatic, text and image output keep distinct request modalities", () => {
  assert.deepEqual(outputSettings("auto", ""), {});
  assert.deepEqual(outputSettings("text", ""), { modalities: ["text"] });
  assert.deepEqual(
    outputSettings("image", "", undefined, { size: "1024x1024" }),
    {
      modalities: ["text", "image"],
      image: { size: "1024x1024" },
    },
  );
});

test("settings and attachments preserve format and reject mismatched downloads", () => {
  assert.deepEqual(outputSettings("mp3", " beta "), {
    modalities: ["text", "audio"],
    audio: { format: "mp3", voice: "beta" },
  });
  assert.deepEqual(outputSettings("pdf", ""), {
    output_file: { format: "pdf" },
  });
  assert.deepEqual(outputSettings("constructor", ""), {});
  assert.deepEqual(outputSettings("video", "", { duration: 5 }), {
    modalities: ["video"],
    video: { duration: 5 },
  });
  assert.equal(fileSize(900), "900 B");
  assert.equal(fileSize(1025), "2 KiB");
  assert.equal(fileSize(1048576), "1.0 MiB");
  const files = artifacts("example", {
    videos: [
      { type: "video_url", video_url: { url: "data:video/mp4;base64,AAAA" } },
    ],
    audio: { format: "wav", data: "AAAA" },
    files: ["a.pdf", "b.csv"].map((filename) => ({
      file: { filename, file_data: "data:application/pdf;base64,AAAA" },
    })),
  });
  assert.deepEqual(
    files.map((f) => f.ext),
    ["mp4", "wav", "pdf"],
  );
});

test("only playable inline formats, named files and plain transcripts become artifacts", () => {
  assert.deepEqual(artifacts("empty", null), []);
  const items = artifacts("reply", {
    images: [
      null,
      {},
      { type: "image_url", image_url: {} },
      { type: "image_url", image_url: { url: "data:image/gif;base64,R0lGOD" } },
    ],
    videos: [
      null,
      {},
      { type: "video_url", video_url: { url: 123 } },
      { type: "video_url", video_url: { url: "https://example.org/" } },
    ],
    audio: { format: "mp3", data: "AA", transcript: "  local script  " },
    files: [
      null,
      {},
      { file: { filename: "reply.txt" } },
      {
        file: {
          filename: "reply.TXT",
          file_data: "data:text/plain;base64,QQ==",
        },
      },
    ],
  });
  assert.deepEqual(
    items.map((item) => item.filename),
    ["ai-gateway-reply-4.gif", "ai-gateway-reply-1.mp3", "reply.TXT"],
  );
  assert.equal(items[1].transcript, "local script");
  assert.equal(items[1].url, "data:audio/mpeg;base64,AA");
  assert.deepEqual(artifacts("reply", { audio: { format: "wav" } }), []);
  const [audio] = artifacts("reply", {
    audio: { format: "wav", data: "AA", transcript: {} },
  });
  assert.equal(audio.transcript, undefined);
});
