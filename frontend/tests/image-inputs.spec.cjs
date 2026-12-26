const { componentTest, expect } = require("./component.cjs");
const test = componentTest("image-input-fixture.tsx");
const button = (page, name) => page.getByRole("button", { name, exact: true });
const input = (page, name) =>
  page.getByLabel("Choose " + name, { exact: true });
const documentFile = (name, size = 4) => ({
  name,
  mimeType: "text/plain",
  buffer: Buffer.alloc(size, 32),
});

async function image(
  page,
  name,
  { width = 4, height = 4, transparent = false, mimeType = "image/png" } = {},
) {
  const data = await page.evaluate(
    ({ width, height, transparent, mimeType }) => {
      const canvas = document.createElement("canvas");
      canvas.width = width;
      canvas.height = height;
      const context = canvas.getContext("2d");
      context.fillStyle = "teal";
      context.fillRect(0, 0, width, height);
      if (transparent) context.clearRect(1, 1, 1, 1);
      return canvas.toDataURL(mimeType).split(",")[1];
    },
    { width, height, transparent, mimeType },
  );
  return { name, mimeType, buffer: Buffer.from(data, "base64") };
}

test("removing an earlier attachment keeps keyboard focus on the same duplicate name", async ({
  page,
}) => {
  const name = "draft.txt";
  await page
    .getByLabel("Attachments", { exact: true })
    .setInputFiles([documentFile(name), documentFile(name, 12)]);
  const actions = button(page, "Remove " + name);
  await actions.last().focus();
  await actions.first().evaluate((element) => element.click());
  await expect(actions).toHaveCount(1);
  await expect(actions).toBeFocused();
  await expect(page.getByRole("listitem")).toContainText("12 B");
  await page.keyboard.press("Enter");
  await expect(actions).toHaveCount(0);
});

test("removing an earlier reference preserves the focused image across renumbering", async ({
  page,
}) => {
  const name = "leaf.png";
  await input(page, "reference images").setInputFiles([
    await image(page, name),
    await image(page, name, { width: 5 }),
  ]);
  await button(page, "Preview reference 2").focus();
  await button(page, "Remove reference 1").evaluate((element) =>
    element.click(),
  );
  await expect(button(page, "Preview reference 1")).toBeFocused();
  await expect(page.getByText(/5 × 4/)).toBeVisible();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Reference 1" });
  await expect(dialog.getByRole("img", { name })).toBeVisible();
  await button(page, "Close preview").click();
  await expect(dialog).toHaveCount(0);
});

const attachments = (page) => page.getByLabel("Attachments", { exact: true });
const preview = (page, label) =>
  page.getByRole("img", { name: label + " preview" });
const target = (page, name) => page.getByLabel("Target").selectOption(name);
const alert = (page) => page.getByRole("alert");

test("invalid attachments are rejected as a batch and the same file can be chosen again", async ({
  page,
}) => {
  const files = attachments(page);
  await files.setInputFiles(documentFile("notes.txt"));
  await files.setInputFiles([
    documentFile("draft.pdf"),
    documentFile("empty.csv", 0),
  ]);
  await expect(alert(page)).toHaveText("empty.csv is empty.");
  await expect(button(page, "Remove draft.pdf")).toHaveCount(0);
  await files.setInputFiles(documentFile("draft.exe"));
  await expect(alert(page)).toHaveText("Unsupported file type for draft.exe.");
  await files.setInputFiles(documentFile("recording.wav", 5 * 1024 * 1024));
  await expect(alert(page)).toHaveText(
    "Attach up to six files totaling 5 MiB.",
  );
  const batch = Array.from({ length: 6 }, (_, i) => documentFile(i + ".json"));
  await files.setInputFiles(batch);
  await expect(page.getByRole("listitem")).toHaveCount(1);
  await button(page, "Remove notes.txt").click();
  await files.setInputFiles(batch);
  await expect(alert(page)).toHaveCount(0);
  await expect(page.getByRole("listitem")).toHaveCount(6);
  await files.setInputFiles([]);
  await expect(page.getByRole("listitem")).toHaveCount(6);
});

test("converting mixed attachments leaves the originals intact until every file can be read", async ({
  page,
}) => {
  const first = await image(page, "source.png");
  const last = await image(page, "reference.webp", { mimeType: "image/webp" });
  await attachments(page).setInputFiles([
    first,
    documentFile("notes.txt"),
    last,
  ]);
  const convert = button(
    page,
    "Use first attachment as source and others as references",
  );
  await convert.click();
  await expect(alert(page)).toHaveText(
    "Choose a still PNG, JPEG or WebP image.",
  );
  await expect(preview(page, "Source image")).toHaveCount(0);
  await expect(page.getByRole("listitem")).toHaveCount(3);
  await button(page, "Remove notes.txt").click();
  await convert.click();
  await expect(preview(page, "Source image")).toHaveAttribute(
    "src",
    "data:image/png;base64," + first.buffer.toString("base64"),
  );
  await expect(preview(page, "Reference 1")).toHaveAttribute(
    "src",
    "data:image/webp;base64," + last.buffer.toString("base64"),
  );
  await expect(page.getByRole("listitem")).toHaveCount(0);
  await expect(alert(page)).toHaveCount(0);
  await expect(page.getByRole("status")).toHaveText("Ready");
});

test("a mismatched replacement never discards a valid source, mask or its protection setting", async ({
  page,
}) => {
  const source = await image(page, "source.png");
  const mask = await image(page, "mask.png", { transparent: true });
  await input(page, "source image").setInputFiles(source);
  const editMask = input(page, "edit mask");
  await editMask.setInputFiles(source);
  await expect(alert(page)).toHaveText(
    "Make the edit area fully transparent in the PNG mask.",
  );
  await button(page, "Keep current selection").click();
  await editMask.setInputFiles(mask);
  const protect = page.getByRole("checkbox", {
    name: "Keep unmasked pixels unchanged",
  });
  await protect.check();
  const replace = input(page, "source image");
  await replace.setInputFiles(await image(page, "small.png", { height: 3 }));
  await expect(alert(page)).toContainText("same pixel dimensions");
  await replace.setInputFiles(
    await image(page, "photo.jpg", { mimeType: "image/jpeg" }),
  );
  await expect(alert(page)).toContainText("Use a PNG source");
  await expect(preview(page, "Source image")).toHaveAttribute(
    "src",
    "data:image/png;base64," + source.buffer.toString("base64"),
  );
  await expect(preview(page, "Edit mask")).toHaveAttribute(
    "src",
    "data:image/png;base64," + mask.buffer.toString("base64"),
  );
  await expect(protect).toBeChecked();
  await button(page, "Remove source image and mask").click();
  await expect(alert(page)).toHaveCount(0);
  await expect(preview(page, "Edit mask")).toHaveCount(0);
  await expect(preview(page, "Source image")).toHaveCount(0);
});

test("replacing a reference at capacity counts the replacement once and preserves its position", async ({
  page,
}) => {
  const source = await image(page, "first.png");
  const replacement = await image(page, "updated.png", { width: 5, height: 4 });
  const mask = await image(page, "edit.png", { transparent: true });
  await input(page, "source image").setInputFiles(source);
  await expect(preview(page, "Source image")).toBeVisible();
  await input(page, "reference images").setInputFiles([source, source]);
  await expect(preview(page, "Reference 2")).toBeVisible();
  await expect(button(page, "Add reference images")).toBeDisabled();
  await input(page, "edit mask").setInputFiles(mask);
  await expect(page.getByText(/4 \/ 4 files/)).toBeVisible();
  await input(page, "reference 1").setInputFiles(replacement);
  await expect(preview(page, "Reference 1")).toHaveAttribute(
    "src",
    "data:image/png;base64," + replacement.buffer.toString("base64"),
  );
  await expect(preview(page, "Reference 2")).toHaveAttribute(
    "src",
    "data:image/png;base64," + source.buffer.toString("base64"),
  );
  await expect(page.getByRole("status")).toHaveText("Ready");
  await button(page, "Remove edit mask").click();
  await expect(preview(page, "Edit mask")).toHaveCount(0);
  await expect(preview(page, "Source image")).toBeVisible();
});

test("file limits include masks and reject an entire oversized selection", async ({
  page,
}) => {
  const ref = await image(page, "logo.png");
  const pick = input(page, "reference images");
  await pick.setInputFiles(Array(5).fill(ref));
  await expect(alert(page)).toHaveText(
    "Use up to 4 files totaling 2 KiB, including the mask.",
  );
  await button(page, "Keep current selection").click();
  await pick.setInputFiles({ ...ref, buffer: Buffer.alloc(2049) });
  await expect(alert(page)).toContainText("2 KiB");
  await expect(preview(page, "Reference 1")).toHaveCount(0);
  await pick.setInputFiles(ref);
  await expect(preview(page, "Reference 1")).toBeVisible();
  await expect(alert(page)).toHaveCount(0);
});

test("switching from a reference target preserves files for the user to resolve", async ({
  page,
}) => {
  await target(page, "unavailable");
  await expect(page.getByRole("group", { name: "Image inputs" })).toHaveCount(
    0,
  );
  await target(page, "generation");
  await expect(page.getByText(/generates images from text only/)).toBeVisible();
  await target(page, "references");
  await attachments(page).setInputFiles(await image(page, "ref.png"));
  await expect(button(page, "Use first attachment as source")).toHaveCount(0);
  await button(page, "Use attachments as references").click();
  await expect(preview(page, "Reference 1")).toBeVisible();
  await target(page, "source");
  await expect(page.getByRole("status")).toContainText(
    "cannot use reference images",
  );
  await expect(button(page, "Add source image")).toBeDisabled();
  await button(page, "Remove reference 1").click();
  await expect(button(page, "Add source image")).toBeEnabled();
  await expect(page.getByText(/Up to 1 input image\./)).toBeVisible();
  await attachments(page).setInputFiles(
    await image(page, "photo.jpg", { mimeType: "image/jpeg" }),
  );
  await button(page, "Use first attachment as source").click();
  await expect(
    page.getByText("Masks are unavailable for this target."),
  ).toBeVisible();
  await target(page, "editor");
  await expect(
    page.getByText("Use a PNG source to add an edit mask."),
  ).toBeVisible();
  await expect(button(page, "Add edit mask")).toBeDisabled();
});

test("a supported mask can guide an edit even when exact pixel protection is unavailable", async ({
  page,
}) => {
  const source = await image(page, "five.png", { width: 5 });
  const mask = await image(page, "mask.png", { width: 5, transparent: true });
  await input(page, "source image").setInputFiles(source);
  await input(page, "edit mask").setInputFiles(mask);
  await expect(
    page.getByRole("checkbox", { name: "Keep unmasked pixels unchanged" }),
  ).toBeDisabled();
  await expect(page.getByText(/Pixel protection requires/)).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("Ready");
});

test("unspecified provider limits use the gateway defaults and preserve a full selection after a model change", async ({
  page,
}) => {
  await target(page, "defaults");
  const first = await image(page, "small.png", { height: 1, width: 1 });
  await input(page, "reference images").setInputFiles(Array(6).fill(first));
  await expect(page.getByText(/6 \/ 6 files .*5\.0 MiB/)).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("Ready");
  await expect(button(page, "Add reference images")).toBeDisabled();
  await target(page, "editor");
  await expect(page.getByRole("status")).toContainText("Too many images");
  await expect(preview(page, "Reference 6")).toBeVisible();
});

test("a failed browser read can be retried without exposing its internal details", async ({
  page,
}) => {
  const file = await image(page, "diagram.png");
  // Simulate losing access to a selected file between selection and reading.
  await page.evaluate(() => {
    const read = File.prototype.arrayBuffer;
    File.prototype.arrayBuffer = function () {
      File.prototype.arrayBuffer = read;
      return Promise.reject("browser file handle disconnected");
    };
  });
  const source = input(page, "source image");
  await source.setInputFiles(file);
  await expect(alert(page)).toHaveText(
    "Couldn’t read this image. Choose another file.",
  );
  await expect(button(page, "Add source image")).toBeEnabled();
  await source.setInputFiles(file);
  await expect(preview(page, "Source image")).toBeVisible();
  await expect(alert(page)).toHaveCount(0);
});

test("a valid header cannot substitute for a decodable photo", async ({
  page,
}) => {
  const file = await image(page, "damaged.png");
  await input(page, "source image").setInputFiles({
    ...file,
    buffer: file.buffer.subarray(0, 33),
  });
  await expect(alert(page)).toHaveText(
    "Couldn’t open damaged.png. Check the file and try again.",
  );
  await expect(preview(page, "Source image")).toHaveCount(0);
});

test("bare format names, hidden names and paths cannot masquerade as uploads", async ({
  page,
}) => {
  const files = attachments(page);
  for (const name of ["png", "pdf"]) {
    await files.setInputFiles(documentFile(name));
    await expect(alert(page)).toHaveText(
      "Unsupported file type for " + name + ".",
    );
    await expect(page.getByRole("listitem")).toHaveCount(0);
  }
  for (const name of [
    ".secret.txt",
    " leading.csv",
    "a".repeat(117) + ".txt",
  ]) {
    await files.setInputFiles(documentFile(name));
    await expect(alert(page)).toHaveText(
      "Use a simple filename up to 120 characters.",
    );
    await expect(page.getByRole("listitem")).toHaveCount(0);
  }
  await files.setInputFiles(documentFile("2026.Notes.TXT"));
  await expect(button(page, "Remove 2026.Notes.TXT")).toBeEnabled();
  await expect(alert(page)).toHaveCount(0);
});
