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
  readFile,
  extension,
} from "../src/features/media/formats.ts";
import { artifacts } from "../src/features/media/result.ts";
import { resolveSourceImports } from "./source-imports.mjs";
const hooks = resolveSourceImports();
const { imageRequest, imageConflict, orderedImages, loadPhoto, savedPhoto } =
  await import("../src/features/media/image-inputs.ts");
hooks.deregister();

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

test("non-text turns and unknown capabilities never enable confirmed media output", () => {
  for (const input of [
    null,
    "image",
    [],
    [null, { role: "assistant", content: "Create an image" }],
    [{ role: "user", content: [{ type: "image_url" }] }],
  ]) {
    assert.equal(lastPrompt(input), "");
  }
  assert.equal(compatible(undefined, [], "image", false), false);
  assert.equal(compatible([], [], "video", false), false);
  assert.equal(compatible(undefined, [], "text", false), true);
  assert.deepEqual(outputSettings("video", "", {}), { modalities: ["video"] });
  assert.deepEqual(outputSettings("image", "", undefined, {}), {
    modalities: ["text", "image"],
  });
});

test("media compatibility checks the format, source modality and all dimensions on the same target", () => {
  const target = {
    input_modalities: ["text", "image"],
    output_modalities: ["text", "audio", "video", "image"],
    web_search: true,
    audio_formats: ["wav"],
    image_references: true,
    image_editing: true,
    image_mask: true,
    image_sizes: ["16x16"],
    image_aspect_ratios: ["1:1"],
    image_qualities: ["high"],
    image_min_edge: 8,
    image_max_pixels: 256,
    video_aspect_ratios: ["16:9"],
    video_durations: [5],
  };
  const picture = new File(["pixel"], "photo.PNG");
  const note = new File(["hi"], "draft.md");
  const clip = new File(["abc"], "voice.wav");
  const image = (
    overrides = {},
    photo = { width: 8, height: 32 },
    variant = {},
  ) =>
    compatible(
      [{ ...target, ...variant }],
      [picture],
      "image",
      true,
      undefined,
      { quality: "high", aspect_ratio: "1:1", ...overrides },
      [photo],
    );
  assert.equal(image(), true);
  assert.equal(image({ quality: "low" }), false);
  assert.equal(image({ aspect_ratio: "3:2" }), false);
  assert.equal(image({ action: "edit", mask: "alpha" }), true);
  assert.equal(
    image({ action: "edit", mask: "alpha" }, undefined, { image_mask: false }),
    false,
  );
  assert.equal(image({}, undefined, { web_search: false }), false);
  assert.equal(image({}, undefined, { image_references: false }), false);
  assert.equal(image({}, { width: 9, height: 32 }), false);
  assert.equal(image({}, { width: 7, height: 8 }), false);
  assert.equal(compatible([target], [note], "wav", false), true);
  assert.equal(compatible([target], [clip], "wav", false), false);
  assert.equal(compatible([target], [], "mp3", false), false);
  assert.equal(
    compatible([target], [picture], "video", false, {
      duration: 5,
      aspect_ratio: "16:9",
    }),
    true,
  );
  assert.equal(
    compatible([target], [], "video", false, { duration: 6 }),
    false,
  );
  assert.equal(
    compatible([target], [], "video", false, { aspect_ratio: "4:3" }),
    false,
  );
  const inferred = {
    ...target,
    output_modalities: null,
    input_modalities: null,
  };
  assert.equal(compatible([inferred], [clip], "text", false), true);
  assert.equal(compatible([inferred], [clip], "video", false), false);
});

function browserGlobal(t, name, value) {
  const original = Object.getOwnPropertyDescriptor(globalThis, name);
  t.after(() => {
    if (original) Object.defineProperty(globalThis, name, original);
    else delete globalThis[name];
  });
  globalThis[name] = value;
}

function installFileReader(t) {
  const reader = { outcome: "success" };
  browserGlobal(
    t,
    "FileReader",
    class {
      async readAsDataURL(blob) {
        if (reader.outcome === "abort") return this.onabort();
        if (reader.outcome === "error") return this.onerror();
        const raw = Buffer.from(await blob.arrayBuffer());
        this.result =
          reader.outcome === "success"
            ? "data:" + blob.type + ";base64," + raw.toString("base64")
            : null;
        this.onload();
      }
    },
  );
  return reader;
}

test("unreadable browser files fail with actionable errors and never send partial content", async (t) => {
  const reader = installFileReader(t);
  const jpeg = new File([Buffer.from("ffd8ff", "hex")], "draft.jpg", {
    type: "image/jpeg",
  });
  const document = new File(["saved"], "notes.txt", { type: "text/plain" });
  assert.deepEqual(await readFile(document), {
    type: "file",
    file: { filename: "notes.txt", file_data: "c2F2ZWQ=" },
  });
  for (const outcome of ["abort", "error"]) {
    reader.outcome = outcome;
    await assert.rejects(
      readFile(document),
      /Could not read notes\.txt\. Attach the file again/,
    );
    await assert.rejects(
      loadPhoto(jpeg, false),
      /Couldn’t read draft\.jpg\. Choose the image again/,
    );
  }
  reader.outcome = "empty";
  await assert.rejects(readFile(document), /Could not read notes\.txt$/);
  await assert.rejects(loadPhoto(jpeg, false), /Couldn’t read draft\.jpg$/);
});

test("image size, mask format and filename restrictions are applied before opening a preview", async () => {
  const oversized = Buffer.alloc(33);
  oversized.write("89504e470d0a1a0a", "hex");
  oversized.writeUInt32BE(8192, 16);
  oversized.writeUInt32BE(4097, 20);
  await assert.rejects(
    loadPhoto(new File([oversized], "poster.png"), false),
    /33,554,432 pixels/,
  );
  const rgb = Buffer.from(oversized);
  rgb.writeUInt32BE(1, 16);
  rgb[25] = 2;
  await assert.rejects(
    loadPhoto(new File([rgb], "mask.png"), true),
    /alpha channel/,
  );
  const large =
    "data:image/png;base64," +
    Buffer.alloc(5 * 1024 ** 2 + 1).toString("base64");
  await assert.rejects(savedPhoto("result.png", large), /exceeds 5 MiB/);
  for (const name of [
    "path/photo.png",
    "bad\u200bname.png",
    "a".repeat(117) + ".png",
    " leading.png",
  ]) {
    await assert.rejects(
      loadPhoto(new File([rgb], name), false),
      /simple filename/,
    );
  }
  for (const f of [
    new File([], "empty.png"),
    new File(["x"], "png"),
    new File(["x"], "space.png "),
    new File(["x"], "logo.png", { type: "image/jpeg" }),
    new File(["x"], "logo.bmp"),
  ]) {
    await assert.rejects(loadPhoto(f, false), /Choose a still/);
  }
  const small = { width: 5, height: 6, file: new File([], "first.png") };
  assert.match(
    imageConflict([{ image_editing: true, image_max_pixels: 29 }], {
      source: small,
      references: [],
    }),
    /dimensions/,
  );
});

test("only a final filename suffix identifies an upload format", () => {
  for (const name of ["png", "pdf", "extensionless", "text."])
    assert.equal(extension(new File(["x"], name)), "");
  assert.equal(extension(new File(["x"], "alpha.v2.Mp3")), "mp3");
});

function decodedImage(t, width, height) {
  installFileReader(t);
  const bitmap = { width, height, damaged: false };
  browserGlobal(t, "window", {
    Image: class {
      async decode() {
        if (bitmap.damaged) throw new Error("Invalid image data");
        this.naturalWidth = bitmap.width;
        this.naturalHeight = bitmap.height;
      }
    },
  });
  return bitmap;
}

test("decoded dimensions are checked even when a JPEG has no readable size in its header", async (t) => {
  const bitmap = decodedImage(t, 8192, 4096);
  const file = new File([Buffer.from("ffd8ff", "hex")], "export.JPG", {
    type: "image/jpeg",
  });
  const photo = await loadPhoto(file, false);
  assert.equal(photo.file, file);
  assert.deepEqual(orderedImages({ references: [photo] }), [photo]);
  assert.equal(photo.url, "data:image/jpeg;base64,/9j/");
  for (const [width, height] of [
    [8192, 4097],
    [0, 10],
    [8, 0],
  ]) {
    Object.assign(bitmap, { width, height });
    await assert.rejects(loadPhoto(file, false), /33,554,432 pixels/);
  }
  bitmap.damaged = true;
  await assert.rejects(loadPhoto(file, false), /Couldn’t open export\.JPG/);
});

test("only fully transparent pixels qualify for masking, including at the bottom right of a large image", async (t) => {
  const width = 2049,
    height = 129;
  decodedImage(t, width, height);
  const png = Buffer.alloc(45);
  png.write("89504e470d0a1a0a", "hex");
  png.writeUInt32BE(13, 8);
  png.write("IHDR", 12);
  png.writeUInt32BE(width, 16);
  png.writeUInt32BE(height, 20);
  png[25] = 6;
  png.write("IDAT", 37);
  const file = new File([png], "edit.png");
  // Stand in for canvas pixel reads beyond the small images decoded in Chromium.
  const canvas = { getContext: () => null };
  browserGlobal(t, "document", { createElement: () => canvas });
  await assert.rejects(loadPhoto(file, true), /Couldn’t inspect this mask/);
  let x, y;
  let cornerAlpha = 1;
  canvas.getContext = () => ({
    clearRect() {},
    drawImage(_source, left, top) {
      x = left;
      y = top;
    },
    getImageData(_left, _top, w, h) {
      const data = new Uint8ClampedArray(4 * w * h).fill(255);
      if (x + w === width && y + h === height)
        data[data.length - 1] = cornerAlpha;
      return { data };
    },
  });
  await assert.rejects(loadPhoto(file, true), /fully transparent/);
  cornerAlpha = 0;
  const mask = await loadPhoto(file, true);
  assert.equal(mask.width, width);
  assert.equal(mask.height, height);
  assert.equal(mask.file, file);
});
