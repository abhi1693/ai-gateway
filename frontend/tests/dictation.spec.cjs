const { test, expect } = require("./screen.cjs");
const { error } = require("./app-data.ts");
const {
  prepare,
  base,
  prompt,
  ready,
  path,
} = require("./playground-screen.cjs");
const { choose } = require("./combobox.cjs");
const {
  target,
  listener,
  fallbackListener,
  voiceRoute,
  transcription,
} = require("./playground-data.ts");

const submit = base + "/transcriptions?*";
const dictate = "Dictate prompt";
const upload = {
  name: "note.ogg",
  mimeType: "audio/ogg",
  buffer: Buffer.from("OggS"),
};
const combo = (page) =>
  page.getByRole("combobox", { name: "Target", exact: true });

async function fileMode({ app, page }, models = () => [listener]) {
  await prepare({ app, page });
  await page.addInitScript(() => {
    window.MediaRecorder = undefined;
  });
  await page.route(base + "/targets?*", (route) => {
    const params = new URL(route.request().url()).searchParams;
    if (!params.has("transcription")) return route.fallback();
    return route.fulfill({ json: models(params) });
  });
}

async function selectFile({ app, page }, file = upload) {
  const chooser = page.waitForEvent("filechooser");
  await app.button(dictate).click();
  await (await chooser).setFiles(file);
}

async function transcribe(screen) {
  await selectFile(screen);
  await screen.app.button("Transcribe").click();
}

async function audioRequest(req) {
  const body = await new Request(req.url(), {
    method: "POST",
    headers: { "content-type": req.headers()["content-type"] },
    body: req.postDataBuffer(),
  }).formData();
  return {
    model: body.get("model"),
    name: body.get("file").name,
    type: body.get("file").type,
    params: Object.fromEntries(new URL(req.url()).searchParams),
  };
}

test("the file fallback rejects empty and oversized clips and never uploads a cancelled choice", async ({
  app,
  page,
}) => {
  await fileMode({ app, page });
  await app.open(ready);
  for (const size of [0, 5 * 1024 ** 2 + 1]) {
    await selectFile({ app, page }, { ...upload, buffer: Buffer.alloc(size) });
    const alert = app.error("Choose a non-empty audio clip up to 5 MiB.");
    await expect(alert).toBeVisible();
    await expect(app.button("Transcribe")).toHaveCount(0);
    await alert.getByRole("button", { name: "Dismiss notification" }).click();
    await expect(alert).toHaveCount(0);
  }
  await selectFile({ app, page });
  await expect(page.getByText(/note.ogg.*Direct recording/)).toBeVisible();
  await app.button("Cancel dictation").click();
  await expect(app.button("Transcribe")).toHaveCount(0);
  await expect(prompt(page)).toBeEnabled();
});

for (const [kind, models, expected] of [
  ["the current target", [listener, voiceRoute, target], target.id],
  ["an alias", [listener, voiceRoute], voiceRoute.id],
  ["a model in the same account", [fallbackListener, listener], listener.id],
  ["the first permitted model", [fallbackListener], fallbackListener.id],
]) {
  test(
    "automatic dictation prefers " +
      kind +
      " and appends the trimmed transcript to the draft",
    async ({ app, page }) => {
      await fileMode({ app, page }, () => models);
      const sent = [];
      await page.route(submit, async (route) => {
        sent.push(await audioRequest(route.request()));
        return route.fulfill({ json: transcription("  notes from today  ") });
      });
      await app.open(ready);
      await prompt(page).fill("Review");
      await transcribe({ app, page });
      await expect(prompt(page)).toHaveValue("Review notes from today");
      await expect(prompt(page)).toBeFocused();
      expect(sent).toEqual([
        {
          model: expected,
          name: upload.name,
          type: upload.mimeType,
          params: {
            token_id: "notebook",
            revision: "7",
            turn_id: expect.stringMatching(/^[a-f0-9]{32}$/),
          },
        },
      ]);
    },
  );
}

test("losing a selected model never silently changes providers and automatic dictation keeps the account restriction", async ({
  app,
  page,
}) => {
  let choices = [listener];
  const reads = [];
  await fileMode({ app, page }, (params) => {
    reads.push(params.get("source"));
    return choices;
  });
  await app.open(path + "?sourceAccount=personal");
  await choose(combo(page), { label: listener.id + " · Dictation" });
  choices = [target];
  await transcribe({ app, page });
  await expect(app.error("Selected dictation model unavailable")).toBeVisible();
  await app.button("Use automatic selection").click();
  choices = [];
  await transcribe({ app, page });
  await expect(app.error("No transcription model or alias")).toBeVisible();
  expect(reads).toEqual(["personal", "personal", "personal"]);
  await expect(prompt(page)).toHaveValue("");
});

test("dictation keeps the draft through a rejected format, throttling and silence, then allows retry", async ({
  app,
  page,
}) => {
  await fileMode({ app, page });
  const results = [
    { status: 400, json: error("Unsupported clip") },
    { status: 429, json: error("Transcription limit") },
    { json: transcription("   ") },
    { json: transcription("  intro ") },
  ];
  await page.route(submit, (route) => route.fulfill(results.shift()));
  await app.open(ready);
  await prompt(page).fill("Add ");
  for (const warning of [
    "personal/listener (audio/ogg) — Unsupported clip",
    "Transcription limit",
    "No speech detected.",
  ]) {
    await transcribe({ app, page });
    await expect(app.error(warning)).toBeVisible();
    await expect(prompt(page)).toHaveValue("Add ");
  }
  await transcribe({ app, page });
  await expect(prompt(page)).toHaveValue("Add intro");
  await expect(prompt(page)).toBeFocused();
  expect(results).toHaveLength(0);
});

for (const [reason, notice] of [
  ["SecurityError", "Microphone access is disabled"],
  ["NotSupportedError", "Microphone access failed (NotSupportedError)"],
  ["OverconstrainedError", "No microphone found"],
  ["AbortError", "The microphone could not start"],
  ["TypeError", "Device unavailable"],
]) {
  test(
    "recording recovers from " + reason + " without sending audio",
    async ({ app, page }) => {
      await prepare({ app, page });
      await app.open(ready);
      await page.evaluate((name) => {
        navigator.mediaDevices.getUserMedia = async () => {
          if (name === "TypeError") throw new TypeError("Device unavailable");
          throw new DOMException("Device unavailable", name);
        };
      }, reason);
      await prompt(page).fill("Keep this text");
      await app.button(dictate).click();
      await expect(app.error(notice)).toBeVisible();
      await expect(prompt(page)).toHaveValue("Keep this text");
      await expect(app.button(dictate)).toBeEnabled();
    },
  );
}

test("cancelling while a clip is transcribing leaves the draft editable and ignores a late result", async ({
  app,
  page,
}) => {
  await fileMode({ app, page });
  let release;
  const hold = new Promise((resolve) => {
    release = resolve;
  });
  await page.route(submit, async (route) => {
    await hold;
    return route.fulfill({ json: transcription("Discard this result") });
  });
  await app.open(ready);
  await prompt(page).fill("Keep this text");
  const sending = page.waitForRequest(submit);
  await transcribe({ app, page });
  const request = await sending;
  const failed = page.waitForEvent("requestfailed", (req) => req === request);
  try {
    await expect(page.getByText("Transcribing…")).toBeVisible();
    await app.button("Cancel dictation").click();
    await expect(prompt(page)).toBeEnabled();
  } finally {
    release();
  }
  await failed;
  await expect(prompt(page)).toHaveValue("Keep this text");
  await expect(app.button(dictate)).toBeEnabled();
  await expect(page.getByText("Discard this result")).toHaveCount(0);
});

test("cancelling a pending permission request releases the microphone if permission arrives later", async ({
  app,
  page,
}) => {
  await prepare({ app, page });
  await app.open(ready);
  await page.evaluate(() => {
    const stream = new AudioContext().createMediaStreamDestination().stream;
    window.track = stream.getAudioTracks()[0];
    navigator.mediaDevices.getUserMedia = () =>
      new Promise((resolve) => {
        window.grantAudio = () => resolve(stream);
      });
  });
  await app.button(dictate).click();
  await expect(page.getByText("Waiting for microphone access…")).toBeVisible();
  await app.button("Cancel dictation").click();
  await page.evaluate(() => window.grantAudio());
  await expect
    .poll(() => page.evaluate(() => window.track.readyState))
    .toBe("ended");
  await expect(app.button(dictate)).toBeEnabled();
  await expect(app.error(/./)).toHaveCount(0);
  await expect(app.button("Stop and transcribe")).toHaveCount(0);
});
