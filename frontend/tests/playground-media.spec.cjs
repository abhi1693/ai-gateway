const { test, expect } = require("./screen.cjs");
const { token, error } = require("./app-data.ts");
const { choose } = require("./combobox.cjs");
const {
  prepare,
  base,
  prompt,
  ready,
  path,
} = require("./playground-screen.cjs");
const {
  chatId,
  speechFormats,
  target,
  chat,
  jobId,
  job,
  result,
  capabilities,
  variant,
  imageTarget,
  imageResult,
  videoTarget,
  hostedVideo,
  audioTarget,
} = require("./playground-data.ts");

const jobs = "**/api/workspace/jobs/" + jobId;
const output = (page) => page.getByRole("combobox", { name: "Output format" });
const preview = (page) =>
  page.getByRole("img", { name: "Source image preview" });
const sourcePath = path + "?from=" + jobId;
const invalid = "data:image/png;base64,iVBORw0KGgoAAAAA";
async function png(page) {
  return page.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width = 5;
    canvas.height = 6;
    canvas.getContext("2d").fillRect(0, 0, 5, 6);
    return canvas.toDataURL();
  });
}
async function media({ page, app }, ...extra) {
  await prepare({ app, page });
  await page.route(base + "/capabilities?*", (route) =>
    route.fulfill({ json: capabilities(variant(), imageTarget, ...extra) }),
  );
}

async function fromJob({ page, app }, data, selector = "") {
  await media({ app, page });
  await page.route(jobs, (route) => route.fulfill({ json: job() }));
  await page.route(jobs + "/result", (route) => route.fulfill({ json: data }));
  await app.open(sourcePath + selector);
}

test("opening the second image from a job copies only that source and requires fresh instructions", async ({
  app,
  page,
}) => {
  const chosen = await png(page);
  await fromJob({ page, app }, imageResult(invalid, chosen), "&image=2");
  await expect(preview(page)).toHaveAttribute("src", chosen);
  await expect(
    page.getByText("Using this job’s image as the source."),
  ).toBeVisible();
  await expect(prompt(page)).toHaveValue("");
  const send = app.button("Send message");
  await expect(send).toBeDisabled();
  await prompt(page).fill("Lighten the background");
  await expect(send).toBeEnabled();
  await choose(output(page), "text");
  await expect(
    page.getByText("Remove your image inputs or switch back to Image."),
  ).toBeVisible();
  await expect(send).toBeDisabled();
  await choose(output(page), "image");
  await expect(preview(page)).toHaveAttribute("src", chosen);
  await expect(send).toBeEnabled();
});

test("a truncated saved job image explains the failure and links back to the job", async ({
  page,
  app,
}) => {
  await fromJob({ page, app }, imageResult(invalid), "&image=1");
  await expect(page.getByText(/Couldn’t open .*\.png/)).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to job" })).toHaveAttribute(
    "href",
    "/w/" + app.data.owner + "/jobs/" + jobId,
  );
});

test("unsent text blocks image editing and a failed decode keeps the other result available", async ({
  page,
  app,
}) => {
  const chosen = await png(page);
  await media({ page, app });
  const response = imageResult(invalid, chosen);
  await page.route(base + "/chats/" + chatId, (route) =>
    route.fulfill({ json: chat({ response }) }),
  );
  await app.open(path + "?chat=" + chatId);
  await expect(app.button("Edit image 1")).toBeVisible();
  await prompt(page).fill("Unsent follow-up");
  await expect(app.button("Edit image 1")).toHaveCount(0);
  await expect(prompt(page)).toHaveValue("Unsent follow-up");
  await prompt(page).clear();
  await app.button("Edit image 1").click();
  await expect(app.error(/Couldn’t open .*\.png/)).toBeVisible();
  await app.button("Edit image 2").click();
  await expect(preview(page)).toHaveAttribute("src", chosen);
  await expect(prompt(page)).toHaveValue("");
  await expect(app.button("Send message")).toBeDisabled();
});

const select = (page, name) =>
  page.getByRole("combobox", { name, exact: true });

test("changing the video aspect ratio keeps a supported duration and drops an incompatible one", async ({
  app,
  page,
}) => {
  await media({ app, page }, videoTarget, hostedVideo);
  await app.open(ready);
  await choose(output(page), "video");
  const ratio = select(page, "Video aspect ratio");
  const duration = select(page, "Video duration");
  await expect(page.getByText(/An OpenAI-hosted render/)).toBeVisible();
  await choose(ratio, "16:9");
  await choose(duration, "8");
  await choose(ratio, "1:1");
  await expect(duration).toHaveAttribute("data-value", "8");
  await choose(ratio, "9:16");
  await expect(duration).toHaveAttribute("data-value", "");
  await duration.click();
  await expect(page.getByRole("option", { name: "8 seconds" })).toHaveCount(0);
  await page.getByRole("option", { name: "4 seconds" }).click();
  await choose(ratio, "");
  await expect(duration).toHaveAttribute("data-value", "4");
  await choose(duration, "");
  await expect(duration).toHaveAttribute("data-value", "");
});

test("a blank audio voice prevents submission until a voice is supplied", async ({
  page,
  app,
}) => {
  await media({ page, app }, audioTarget);
  await app.open(ready);
  await choose(output(page), "wav");
  const voice = page.getByRole("textbox", { name: "Voice" });
  await prompt(page).fill("Greet the audience.");
  await voice.fill("  ");
  await expect(page.getByText("Enter a voice for audio output.")).toBeVisible();
  await expect(app.button("Send message")).toBeDisabled();
  await voice.fill("ember");
  await expect(app.button("Send message")).toBeEnabled();
});

test("image mode preserves a document until the user chooses to remove it", async ({
  page,
  app,
}) => {
  await media({ page, app });
  await app.open(ready);
  await page.getByLabel("Attachments", { exact: true }).setInputFiles({
    name: "draft.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("Project brief"),
  });
  await expect(page.getByText("draft.txt", { exact: true })).toBeVisible();
  await choose(output(page), "image");
  await expect(
    page.getByText("Remove other attachments before working with images."),
  ).toBeVisible();
  await expect(app.button("Send message")).toBeDisabled();
  await choose(output(page), "text");
  await expect(page.getByText("draft.txt", { exact: true })).toBeVisible();
});

test("speech settings must work on a single route and reset when changing the audio format", async ({
  page,
  app,
}) => {
  await prepare({ page, app });
  await page.route(base + "/targets?*", (route) =>
    route.fulfill({ json: [{ ...target, is_alias: true }] }),
  );
  await page.route(base + "/speech/capabilities?*", (route) =>
    route.fulfill({ json: speechFormats }),
  );
  const attempts = [];
  await page.route(base + "/speech", (route) => {
    attempts.push(route.request().postDataJSON());
    return route.fulfill({ status: 429, json: error("Speech quota reached") });
  });
  await app.open(ready);
  await choose(output(page), "speech");
  await choose(select(page, "Target"), target.id);
  const script = page.getByRole("textbox", { name: "Script", exact: true });
  await script.fill("X");
  await expect(page.getByText("1 character", { exact: true })).toBeVisible();
  const voice = select(page, "Voice");
  await expect(voice).toHaveAttribute("data-value", "beta");
  const speed = page.getByRole("spinbutton", { name: "Speed" });
  const instructions = page.getByLabel("Voice instructions (optional)");
  const generate = app.button("Generate and play");
  await instructions.fill("Briefly");
  await speed.fill("2");
  await expect(generate).toBeDisabled();
  await expect(
    page.getByText(/No route supports this combination/),
  ).toBeVisible();
  await speed.fill("1.5");
  await generate.click();
  await expect(app.error("Speech quota reached")).toBeVisible();
  await choose(select(page, "Audio format"), "mp3");
  await expect(speed).toHaveCount(0);
  await expect(instructions).toHaveCount(0);
  await expect(generate).toBeDisabled();
  await page.getByRole("textbox", { name: "Voice ID" }).fill("  private-id  ");
  await generate.click();
  await expect.poll(() => attempts.length).toBe(2);
  expect(attempts.map((a) => a.request)).toEqual([
    {
      model: target.id,
      input: "X",
      voice: "beta",
      speed: 1.5,
      instructions: "Briefly",
      response_format: "wav",
    },
    {
      model: target.id,
      input: "X",
      voice: "private-id",
      response_format: "mp3",
    },
  ]);
  expect(attempts[0].turn_id).not.toBe(attempts[1].turn_id);
  await expect(script).toHaveValue("X");
  await app.button("Back to chat").click();
  await expect(prompt(page)).toBeVisible();
});

test("the catalog is bound to the selected credential until the account filter is cleared", async ({
  page,
  app,
}) => {
  await prepare({ app, page });
  app.data.tokens = [
    token(),
    token({ id: "second", name: "Second", status: "pending" }),
    token({ id: "retired", name: "Retired", status: "paused" }),
    token({ id: "old", policy: { expires: 1 } }),
  ];
  const queries = [];
  await page.route(base + "/targets?*", (route) => {
    const q = new URL(route.request().url()).searchParams;
    queries.push([q.get("token_id"), q.get("source"), q.has("transcription")]);
    return route.fulfill({
      json: q.get("token_id") === "notebook" ? [target] : [],
    });
  });
  await app.open(path + "?sourceAccount=personal");
  const credential = select(page, "API token");
  await credential.click();
  await expect(page.getByRole("option", { name: /retired|old/i })).toHaveCount(
    0,
  );
  await page.getByRole("option", { name: /Notebook/ }).click();
  const picker = select(page, "Target");
  await choose(picker, target.id);
  await prompt(page).fill("Hello");
  await expect(app.button("Send message")).toBeEnabled();
  await choose(credential, "second");
  await expect(app.button("Send message")).toBeDisabled();
  await expect(picker).toHaveAttribute("data-value", "");
  await app.button("Show all targets").click();
  await expect(page.getByText("Models from personal")).toHaveCount(0);
  for (const dictation of [true, false]) {
    await expect
      .poll(() => queries.filter((q) => q[2] === dictation))
      .toEqual([
        ["notebook", "personal", dictation],
        ["second", "personal", dictation],
        ["second", null, dictation],
      ]);
  }
  await expect(picker).toHaveAttribute("data-value", "");
  await expect(app.button("Send message")).toBeDisabled();
});

for (const [requested, format, playing] of [
  ["audio", "wav", true],
  ["audio", "auto", false],
  ["mp4", "video", false],
  ["png", "auto", false],
]) {
  test(
    "reusing job output " +
      requested +
      " selects " +
      format +
      " output without reviving old files",
    async ({ app, page }) => {
      const data = result({
        requested_output: requested,
        ...(playing
          ? {
              choices: [
                { message: { audio: { format: "wav", data: "YWJj" } } },
              ],
            }
          : {}),
      });
      await fromJob({ app, page }, data);
      await expect(output(page)).toHaveAttribute("data-value", format);
      await expect(prompt(page)).toHaveValue("Explain streams");
      await expect(page.getByRole("link", { name: /Download/ })).toHaveCount(0);
    },
  );
}
