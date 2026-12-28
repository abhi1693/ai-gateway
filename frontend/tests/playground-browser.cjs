const { choose: pickOption } = require("./combobox.cjs");
// Run via scripts/test-postgres.sh --browser against the production export.
const { chromium } = require("playwright");
const checkTables = require("./table.cjs");
const checkPageSpacing = require("./page-spacing.cjs");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

async function run({ origin, organization, workspace, cookies, job }) {
  const orgPath = "/o/" + organization;
  const base = origin + orgPath + "/w/" + workspace;
  const browser = await chromium.launch({
    headless: true,
    channel: "chrome",
    args: [
      "--use-fake-device-for-media-stream",
      "--use-fake-ui-for-media-stream",
    ],
  });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
  });
  const foreign = [],
    errors = [];
  await context.route("**/*", (route) => {
    const u = new URL(route.request().url());
    if (u.origin === origin) return route.continue();
    foreign.push(u.origin);
    return route.abort();
  });
  await context.addCookies(
    Object.entries(cookies).map(([name, value]) => ({
      name,
      value,
      url: origin,
      httpOnly: true,
      sameSite: "Lax",
    })),
  );
  const p = await context.newPage();
  const coverage = await require("./coverage.cjs")(p, "playground");
  // Save the current document's counters before moving to a different turn
  // or reloading. Waiting until the next screenshot loses the previous page.
  async function visit(url) {
    await coverage?.snapshot();
    if (url) await p.goto(url);
    else await p.reload();
  }

  p.setDefaultTimeout(8000);
  p.on("pageerror", (err) => errors.push(err.message));
  const get = (role, name) => p.getByRole(role, { name, exact: true });
  const button = (name) => get("button", name);
  const link = (name) => get("link", name);
  const choose = async () => {
    assert.equal(await button("Enter target manually").count(), 0);
    await get("combobox", "Target").click();
    await get("searchbox", "Search options").fill("first/m");
    await get("option", "first/m").click();
  };
  const prompt = get("textbox", "Prompt");
  const waitReady = () =>
    p.waitForSelector(".pg-send[aria-label='Send message']:enabled");
  const capture = async (name, width = 1440, height = 900) => {
    await coverage?.snapshot();
    await p.setViewportSize({ width, height });
    await p.evaluate(() => document.fonts.ready);
    await checkPageSpacing(p, name);
    assert(
      await p.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth + 1,
      ),
      name + " overflow",
    );
    if (process.env.BROWSER_ARTIFACTS)
      await p.screenshot({
        path: process.env.BROWSER_ARTIFACTS + "/" + name + ".png",
        fullPage: true,
      });
  };
  try {
    await visit(base + "/playground");
    await choose();
    await button("Inspect request").click();
    await button("Settings").click();
    await pickOption(get("combobox", "API"), "responses");
    await prompt.fill("Say hello");
    await waitReady();
    await button("Send message").click();
    await p.getByText("Hi", { exact: true }).waitFor();
    await get("checkbox", "Run in background").check();
    await pickOption(get("combobox", "Response format"), "schema");
    await prompt.fill("Answer as JSON");
    await waitReady();
    await button("Send message").click();
    await p
      .getByText(/Background reply/)
      .first()
      .waitFor();
    await visit();
    await p
      .getByText(/Background reply/)
      .first()
      .waitFor();
    await prompt.fill("Cancel in background");
    await waitReady();
    await button("Send message").click();
    await button("Stop generating").waitFor();
    await visit();
    await button("Stop generating").click();
    await p.getByText("Generation stopped.", { exact: true }).waitFor();
    await visit(base + "/playground?target=first%2Fmissing");
    await p.getByText(/This target is unavailable/).waitFor();
    await prompt.fill("Do not send this");
    assert(await button("Send message").isDisabled());
    await get("combobox", "Target").click();
    const search = get("searchbox", "Search options");
    await search.fill("missing");
    await p.getByText("No matches", { exact: true }).waitFor();
    await search.press("Escape");
    assert(
      await get("combobox", "Target").evaluate(
        (el) => el === document.activeElement,
      ),
    );
    await pickOption(get("combobox", "Output format"), "speech");
    await pickOption(get("combobox", "Target"), "first/speaker");
    await pickOption(get("combobox", "Voice"), { label: "Custom voice ID" });
    await get("textbox", "Voice ID").fill("private");
    await pickOption(get("combobox", "Voice"), { label: "beta" });
    await get("textbox", "Script").fill("Hello world");
    const speed = get("spinbutton", "Speed");
    await speed.fill("5");
    assert(await button("Generate and play").isDisabled());
    await speed.fill("");
    await p.setViewportSize({ width: 390, height: 844 });
    await button("Generate and play").click();
    await link("Download WAV").waitFor();
    await p.waitForFunction(
      () => document.querySelector(".pg-recording audio")?.played.length > 0,
    );
    const [file] = await Promise.all([
      p.waitForEvent("download"),
      link("Download WAV").click(),
    ]);
    assert.equal(file.suggestedFilename(), "speech.wav");
    const player = await p.locator(".pg-recording audio").boundingBox();
    assert(player.y >= 0 && player.y + player.height <= 844);
    await capture("speech-mobile", 390, 844);
    await capture("speech");
    const recording = p.locator(".pg-recording");
    await get("textbox", "Script").fill("Next draft");
    await recording.locator("summary").click();
    assert.equal(
      await recording.locator("details p").innerText(),
      "Hello world",
    );
    assert.equal(
      await recording
        .locator("audio")
        .evaluate((el) => el.textTracks[0].cues[0].text),
      "Hello world",
    );
    await recording.locator("summary").click();
    await get("textbox", "Script").fill("Hello world");
    const audio = p.locator(".pg-recording audio");
    await audio.evaluate((el) => {
      el.play = () =>
        Promise.reject(new DOMException("Blocked", "NotAllowedError"));
    });
    await button("Generate and play").click();
    const hint = p.getByText(/Press Play to listen/);
    await hint.waitFor();
    await audio.evaluate((el) => {
      delete el.play;
      return el.play();
    });
    await hint.waitFor({ state: "hidden" });
    await button("Back to chat").click();
    assert.equal(await prompt.inputValue(), "Do not send this");
    await choose();
    await prompt.fill("Please summarize");
    await capture("microphone");
    for (const [name, message] of [
      ["NotFoundError", "No microphone found"],
      ["NotAllowedError", "Microphone access was denied"],
      ["NotReadableError", "The microphone could not start"],
    ]) {
      await p.evaluate((name) => {
        navigator.mediaDevices.getUserMedia = async () => {
          delete navigator.mediaDevices.getUserMedia;
          throw new DOMException("fixture", name);
        };
      }, name);
      await button("Dictate prompt").click();
      await p.getByText(message, { exact: false }).waitFor();
      assert.equal(await prompt.inputValue(), "Please summarize");
      await p
        .locator("[data-sonner-toast][data-type=error]")
        .filter({ hasText: message })
        .getByRole("button", { name: "Dismiss notification" })
        .click();
    }
    await get("combobox", "Target").click();
    await get("searchbox", "Search options").fill("other-listener");
    await get("option", "first/other-listener · Dictation").click();
    assert.equal(await prompt.inputValue(), "Please summarize");
    await button("Dictate prompt").click();

    await button("Stop and transcribe").waitFor();
    await p.waitForFunction(() =>
      document
        .querySelector(".pg-dictation time")
        ?.textContent?.match(/0:0[1-9]/),
    );
    assert(await button("Send message").isDisabled());
    assert.equal(await get("combobox", "Transcription model").count(), 0);
    await p
      .getByText("Recording · first/other-listener", { exact: true })
      .waitFor();
    await capture("recording");
    await button("Stop and transcribe").click();
    await p.waitForFunction(
      () =>
        document.querySelector(".pg-input")?.value ===
        "Please summarize Microphone transcript",
    );
    assert.equal(
      await get("combobox", "Target").getAttribute("data-value"),
      "first/m",
    );
    await capture("dictated");
    await capture("dictated-mobile", 390, 844);
    await button("Use automatic selection").click();
    await button("Dictate prompt").click();
    await p.getByText("Recording · first/listener", { exact: true }).waitFor();
    await button("Cancel dictation").click();
    assert.equal(
      await prompt.inputValue(),
      "Please summarize Microphone transcript",
    );
    await p.setViewportSize({ width: 1440, height: 900 });
    await p.evaluate(() =>
      Object.defineProperty(window, "isSecureContext", {
        value: false,
        configurable: true,
      }),
    );
    const [picker] = await Promise.all([
      p.waitForEvent("filechooser"),
      button("Dictate prompt").click(),
    ]);
    await picker.setFiles({
      name: "voice.wav",
      mimeType: "audio/wav",
      buffer: readFileSync(await file.path()),
    });
    await p.getByText(/HTTP sends audio unencrypted/).waitFor();
    assert.equal(
      await prompt.inputValue(),
      "Please summarize Microphone transcript",
    );
    await button("Transcribe").click();
    await p.waitForFunction(
      () =>
        document.querySelector(".pg-input")?.value ===
        "Please summarize Microphone transcript File transcript",
    );
    await visit(base + "/jobs");
    await get("table", "jobs")
      .getByRole("link", { name: "Open job " + job.slice(0, 8) })
      .waitFor();
    await checkTables(p, "Jobs");
    assert.equal(await get("combobox", "Rows per page").count(), 1);
    await coverage?.snapshot();
    await link("Open Playground").click();
    await get("heading", "Playground").waitFor();
    await choose();
    await capture("playground");
    await button("Web search").click();
    const engine = get("combobox", "Search provider");
    if (await engine.count()) {
      assert.equal(await engine.getAttribute("data-value"), "provider");
      await pickOption(engine, "searxng");
    }
    assert.equal(await get("textbox", "Search query").count(), 0);
    const first = "Give me a short example.";
    await prompt.fill(first);
    await waitReady();
    await button("Inspect request").click();
    await button("Validate").click();
    await p.getByText(/"valid": true/).waitFor();
    assert(!p.url().includes("?chat="));
    await button("Send message").click();
    await p.waitForURL(/\/playground\?chat=[a-f0-9]{32}$/);
    const chat = p.url();
    assert(!chat.includes(first));
    await link("View trace").waitFor();
    await p.getByText("A reply 🦊", { exact: true }).waitFor();
    await button("SearXNG · 1 search").first().click();
    const details = get("dialog", "SearXNG search");
    await details.getByText(first, { exact: true }).waitFor();
    assert.equal(
      await details
        .getByRole("link", { name: /Search fixture/ })
        .getAttribute("href"),
      "https://example.org/docs",
    );
    await details.getByRole("button", { name: "Close" }).click();
    await button("Web search").click();
    await button("Messages").click();
    await button("Add message").click();
    await get("textbox", "Message 1").fill("Use plain language.");
    await button("Settings").click();
    await get("checkbox", "Stream response").uncheck();
    const second =
      "Show me a Python function that calculates the average of a list.";
    await prompt.fill(second);
    await prompt.press("Enter");
    await button("Copy code").waitFor();
    await p.getByText("Turn 2 of 2").waitFor();
    assert.equal(await p.locator(".pg-markdown table").count(), 1);
    await checkTables(p, "Playground message");
    assert.equal(
      await p.locator(".pg-markdown img,.pg-markdown script").count(),
      0,
    );
    assert.equal(
      await link("Documentation").getAttribute("rel"),
      "noopener noreferrer nofollow",
    );
    await button("Response").click();
    await capture("playground-response");
    await visit();
    await button("Copy code").waitFor();
    await p.getByLabel("Temperature", { exact: true }).fill("0.3");
    const regeneration = p.waitForRequest(
      (request) =>
        request.method() === "POST" &&
        request.url().endsWith("/api/workspace/playground/chat"),
    );
    await button("Regenerate").click();
    assert.equal(
      (await regeneration).postDataJSON().bypass_response_cache,
      true,
    );
    await p.getByText("Turn 3 of 3").waitFor();
    await link("Previous turn").click();
    await p.getByText("Turn 2 of 3").waitFor();
    await button("Chat history").click();
    await button("Rename " + first).click();
    await get("textbox", "Chat name").fill("Python examples");
    await button("Save chat name").click();
    await button("Rename Python examples").waitFor();
    await p.getByText("Chat renamed.", { exact: true }).waitFor();
    await capture("playground-history");
    await button("Close history").click();
    await coverage?.snapshot();
    await link("New chat").click();
    await choose();
    await prompt.fill("Slow reply");
    await waitReady();
    await button("Send message").click();
    await p.getByText("Started slowly", { exact: true }).waitFor();
    await button("Stop generating").click();
    await p.getByText("Generation stopped.", { exact: true }).waitFor();
    await visit();
    await p.getByText("Generation stopped.", { exact: true }).waitFor();
    await button("Retry").waitFor();
    await visit(chat);
    await button("Copy code").waitFor();
    await capture("playground-narrow", 320, 640);
    const sendBounds = await button("Send message").boundingBox();
    const formatBounds = await get("combobox", "Output format").boundingBox();
    assert(
      Math.abs(sendBounds.y - formatBounds.y) < 8,
      "Send wrapped below the controls",
    );
    await capture("playground-phone", 390, 844);
    await button("Inspect request").click();
    await get("dialog", "Playground inspector").waitFor();
    await button("Edit JSON").click();
    await get("textbox", "Request JSON").fill(
      JSON.stringify({ messages: [{ role: "user", content: "bad" }] }),
    );
    await button("Close inspector").click();
    await button("Send message").click();
    await button("Retry").waitFor();
    assert(
      !(await p.locator("body").innerText()).includes(
        "sensitive upstream error",
      ),
    );
    await button("Chat history").click();
    await button("Delete Python examples?").click();
    await coverage?.snapshot();
    await button("Delete chat").click();
    await p.waitForURL(base + "/playground");
    await p.getByText("Chat deleted.", { exact: true }).waitFor();
    await button("Chat history").click();
    await button("Rename Slow reply").waitFor();
    assert.equal(await button("Rename Python examples").count(), 0);
    await p.setViewportSize({ width: 1440, height: 900 });
    await visit(base + "/playground");
    await choose();
    await prompt.fill("Summarize this attachment.");
    const upload = p.getByLabel("Attachments", { exact: true });
    await upload.setInputFiles({
      name: "notes.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("Project checkpoint 4298"),
    });
    await button("Remove notes.txt").waitFor();
    assert.equal(await upload.inputValue(), "");
    await pickOption(get("combobox", "Output format"), "txt");
    await waitReady();
    await button("Inspect request").click();
    assert.equal(
      await get("region", "Next request").evaluate(
        (element) => element.tagName,
      ),
      "SECTION",
    );
    await p
      .locator(".pg-json pre")
      .filter({ hasText: /inline file/ })
      .waitFor();
    assert(
      !(await p.locator(".pg-json").innerText()).includes(
        "UHJvamVjdCBjaGVja3BvaW50IDQyOTg=",
      ),
    );
    await button("Send message").click();
    const doc = link("Download TXT");
    await doc.waitFor();
    await visit();
    await doc.waitFor();
    assert((await p.locator(".pg-parts").innerText()).includes("notes.txt"));
    const [download] = await Promise.all([
      p.waitForEvent("download"),
      doc.click(),
    ]);
    assert.equal(
      readFileSync(await download.path(), "utf8").trim(),
      "A reply 🦊",
    );
    await capture("playground-document");
    // Custom Chat Completions JSON can interleave text with file parts. A
    // subsequent message must not reorder or duplicate the earlier content.
    await coverage?.snapshot();
    await link("New chat").click();
    await choose();
    await button("Inspect request").click();
    await button("Edit JSON").click();
    const ordered = {
      role: "user",
      content: [
        { type: "text", text: "Read this first." },
        {
          type: "file",
          file: {
            filename: "input.txt",
            file_data: Buffer.from("Reference contents").toString("base64"),
          },
        },
        { type: "text", text: "Then summarize it." },
      ],
    };
    await get("textbox", "Request JSON").fill(
      JSON.stringify({ messages: [ordered] }),
    );
    await button("Send message").click();
    await link("View trace").waitFor();
    await prompt.fill("Now translate it.");
    const followUp = p.waitForRequest((r) =>
      r.url().endsWith("/playground/chat"),
    );
    await button("Send message").click();
    const sent = (await followUp).postDataJSON().request.messages;
    assert.deepEqual(sent[0], ordered);
    assert.equal(sent.length, 3);
    await p.getByText("Turn 2 of 2").waitFor();
    // Stopping a non-streaming call can precede receipt of the chat ID.
    await coverage?.snapshot();
    await link("New chat").click();
    await choose();
    await get("checkbox", "Stream response").uncheck();
    await prompt.fill("Stop before headers");
    const pending = p.waitForRequest((r) =>
      r.url().endsWith("/playground/chat"),
    );
    await button("Send message").click();
    const turn = (await pending).postDataJSON().turn_id;
    await p.waitForFunction(
      async (args) => {
        const res = await fetch(
          "/api/workspace/playground/chats/" + args.turn,
          { headers: { "X-Workspace-ID": args.workspace } },
        );
        return res.ok && (await res.json()).status === "running";
      },
      { turn, workspace },
      { timeout: 5000 },
    );
    await button("Stop generating").click();
    await p.getByText("Generation stopped.", { exact: true }).waitFor();
    assert.equal(p.url(), base + "/playground?chat=" + turn);
    await visit(base + "/jobs/" + job);
    await link("Continue in Playground").waitFor();
    await p.getByRole("heading", { name: "Result", exact: true }).waitFor();
    assert.equal(await get("textbox", "Follow-up").count(), 0);
    await p.getByText("A job created by a client.", { exact: true }).waitFor();
    await p.getByText("A reply 🦊", { exact: true }).waitFor();
    await capture("playground-job");
    await button("Restart job " + job.slice(0, 8) + "?").click();
    const processing = get("combobox", "Processing");
    await pickOption(processing, "batch");
    await button("Restart job").click();
    await p
      .getByText("Choose a direct OpenAI API chat model or a compatible alias.")
      .waitFor();
    assert.equal(await p.getByText("Job submitted for restart.").count(), 0);
    await button("Cancel").click();
    await link("Reuse prompt").click();
    await prompt.waitFor();
    assert.equal(await prompt.inputValue(), "A job created by a client.");
    await visit(base + "/jobs/" + job);
    await link("Continue in Playground").click();
    await p.getByText("A reply 🦊", { exact: true }).waitFor();
    assert(
      !(await p.locator("body").innerText()).includes(
        "Private system message.",
      ),
    );
    await prompt.fill("Continue that thought.");
    await waitReady();
    await button("Send message").click();
    await link("View trace").waitFor();
    assert.equal(await p.locator(".pg-message").count(), 4);
    assert.equal(await p.locator(".pg-metrics .cost-inline").count(), 0);
    assert.equal(
      await p.getByText(/unpriced|unresolved|calls priced/i).count(),
      0,
    );
    await visit(base + "/playground");
    await get("combobox", "Target").click();
    await get("searchbox", "Search options").fill("native/m");
    await get("option", "native/m").click();
    await button("Web search").click();
    assert.equal(await engine.getAttribute("data-value"), "provider");
    await prompt.fill("Use hosted search");
    await waitReady();
    await button("Send message").click();
    await button("OpenAI · 1 search").first().waitFor();
    await p
      .locator('.pg-markdown a[href="https://example.org/native"]')
      .waitFor();
    await button("OpenAI · 1 search").first().click();
    await get("dialog", "OpenAI search").getByText("native query").waitFor();
    await p.keyboard.press("Escape");
    await visit(base + "/budgets");
    await button("New budget").click();
    await get("dialog", "New budget").getByLabel("Limit in USD").fill("1");
    await pickOption(
      get("dialog", "New budget").getByLabel("When the limit is reached"),
      "enforce",
    );
    await button("Create budget").click();
    await p
      .getByRole("progressbar", { name: "Spend against This workspace" })
      .waitFor();
    await visit(base + "/playground");
    await choose();
    await prompt.fill("A request without a model rate");
    await waitReady();
    await button("Send message").click();
    await p.getByText(/Add input and output rates in Models/).waitFor();
    assert.equal(await button("Retry").count(), 0);
    await capture("playground-budget");
    await visit();
    await p.getByText(/Add input and output rates in Models/).waitFor();
    assert.equal(
      await p.getByText(/unpriced|unresolved|calls priced/i).count(),
      0,
    );
    assert.deepEqual(foreign, []);
    assert.deepEqual(errors, []);
    await coverage?.finish();
  } catch (error) {
    console.error(errors, (await p.locator("body").innerText()).slice(-1200));
    if (process.env.BROWSER_ARTIFACTS)
      await p.screenshot({
        path: process.env.BROWSER_ARTIFACTS + "/pg-failure.png",
        fullPage: true,
      });
    throw error;
  } finally {
    await browser.close();
  }
}
run(JSON.parse(readFileSync(0, "utf8"))).catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
