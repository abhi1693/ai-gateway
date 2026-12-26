const { test, expect } = require("./screen.cjs");
const { error } = require("./app-data.ts");
const {
  prepare,
  base,
  prompt,
  ready,
  path,
} = require("./playground-screen.cjs");
const {
  chatId,
  chat,
  jobId,
  job,
  result,
  targetName,
  history,
  turnId,
} = require("./playground-data.ts");
const jobs = "**/api/workspace/jobs/" + jobId;
const message = (page, value) => page.getByText(value, { exact: true });
const send = "Send message";
test("restarting an expired job ignores a stale image selector and never loads the missing result", async ({
  app,
  page,
}) => {
  await prepare({ app, page });
  await page.route(jobs, (route) =>
    route.fulfill({ json: job({ status: "expired", input_available: false }) }),
  );
  await app.open(path + "?restart=" + jobId + "&image=1");
  await expect(
    page.getByText("The original input expired. Enter a new prompt."),
  ).toBeVisible();
  await expect(prompt(page)).toHaveValue("");
});

test("a rejected bookmark cannot read the valid chat from the other parameter", async ({
  app,
  page,
}) => {
  const reads = [];
  await page.route(base + "/chats/" + chatId, (route) => {
    reads.push(route.request().url());
    return route.fulfill({ json: chat() });
  });
  await app.open(path + "?chat=" + chatId + "&job=invalid");
  await expect(message(page, "Invalid workspace link.")).toBeVisible();
  await expect(page.getByRole("link", { name: "New chat" })).toHaveAttribute(
    "href",
    "/w/" + app.data.owner + path,
  );
  await app.snapshot();
  expect(reads).toEqual([]);
});

test("ambiguous saved records are rejected before reading any chat or job", async ({
  app,
  page,
}) => {
  const reads = [];
  for (const resource of [base + "/chats/**", "**/api/workspace/jobs/**"]) {
    await page.route(resource, (route) => {
      reads.push(route.request().url());
      return route.fulfill({
        status: 400,
        json: error("Unexpected record request"),
      });
    });
  }
  for (const selection of [
    "chat=" + chatId + "&chat=" + turnId,
    "chat=" + chatId + "&job=" + jobId,
    "from=" + jobId + "&restart=" + jobId,
    "job=" + jobId + "&from=invalid",
    "chat=",
    "from=invalid",
  ]) {
    await app.open(path + "?" + selection);
    await expect(message(page, "Invalid workspace link.")).toBeVisible();
    await expect(page.getByRole("link", { name: "New chat" })).toBeVisible();
    await app.snapshot();
  }
  expect(reads).toEqual([]);
});

test("selecting a saved turn only requests its number, and a failed lookup offers a fresh start", async ({
  app,
  page,
}) => {
  const reads = [];
  await page.route(base + "/chats/" + chatId + "**", (route) => {
    reads.push(Object.fromEntries(new URL(route.request().url()).searchParams));
    return route.fulfill({ status: 404, json: error("Conversation expired") });
  });
  await app.open(path + "?chat=" + chatId + "&turn=2&token=private");
  await expect(message(page, "Conversation expired")).toBeVisible();
  await expect(page.getByRole("link", { name: "New chat" })).toBeVisible();
  expect(reads).toEqual([{ number: "2" }]);
});

test("continuing a job copies visible exchanges while a fresh draft reuses only the last prompt", async ({
  app,
  page,
}) => {
  await prepare({ app, page });
  await page.route(jobs, (route) => route.fulfill({ json: job() }));
  await page.route(jobs + "/result", (route) =>
    route.fulfill({ json: result() }),
  );
  await app.open(path + "?job=" + jobId);
  await expect(message(page, "Explain streams")).toBeVisible();
  await expect(message(page, "A sequence of events")).toBeVisible();
  await expect(message(page, "Not copied")).toHaveCount(0);
  await expect(prompt(page)).toHaveValue("");
  await app.open(path + "?from=" + jobId + "&image=0");
  await expect(prompt(page)).toHaveValue("Explain streams");
  await expect(message(page, "A sequence of events")).toHaveCount(0);
});

const chatPath = base + "/chats/" + chatId;
const submission = base + "/chat";
const chatUrl = path + "?chat=" + chatId;

for (const [label, source] of [
  ["job", "record"],
  ["result", "result"],
]) {
  test(
    "an unavailable " +
      label +
      " offers a fresh chat and keeps unavailable output out of the prompt",
    async ({ app, page }) => {
      const expired = { status: 410, json: error("No saved " + label) };
      await page.route(jobs, (route) =>
        route.fulfill(source === "record" ? expired : { json: job() }),
      );
      await page.route(jobs + "/result", (route) =>
        route.fulfill(source === "result" ? expired : { json: result() }),
      );
      await app.open(path + "?from=" + jobId);
      await expect(message(page, "No saved " + label)).toBeVisible();
      await expect(prompt(page)).toHaveCount(0);
    },
  );
}

test("missing job images stay recoverable via the originating job", async ({
  app,
  page,
}) => {
  await page.route(jobs, (route) => route.fulfill({ json: job() }));
  await page.route(jobs + "/result", (route) =>
    route.fulfill({ json: result() }),
  );
  await app.open(path + "?from=" + jobId + "&image=1");
  await expect(message(page, "The image is unavailable.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to job" })).toHaveAttribute(
    "href",
    "/w/" + app.data.owner + "/jobs/" + jobId,
  );
});

test("validation errors remain visible without navigating or saving a turn", async ({
  app,
  page,
}) => {
  await prepare({ app, page });
  const writes = [];
  await page.route(submission, (route) => {
    const body = route.request().postDataJSON();
    writes.push(body);
    return route.fulfill({
      status: 422,
      json: error("Sampling cannot be combined"),
    });
  });
  await app.open(ready);
  await prompt(page).fill("Check the sample");
  await app.button("Inspect request").click();
  await app.button("Validate").click();
  await expect(page.getByText(/"valid": false/)).toContainText(
    "Sampling cannot be combined",
  );
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({
    validate_only: true,
    token_id: "notebook",
    revision: 7,
    request: { model: targetName },
  });
  expect(new URL(page.url()).searchParams.has("chat")).toBe(false);
  await expect(prompt(page)).toHaveValue("Check the sample");
});

test("losing the network before response headers recovers by turn id without a second send", async ({
  app,
  page,
}) => {
  await prepare({ app, page });
  const writes = [],
    reads = [];
  await page.route(submission, (route) => {
    writes.push(route.request().postDataJSON());
    return route.abort("connectionreset");
  });
  await page.route(base + "/chats/*", (route) => {
    const { turn_id, request } = writes[0];
    const saved = chat({ request });
    saved.chat.head = turn_id;
    reads.push(new URL(route.request().url()).pathname.split("/").at(-1));
    return route.fulfill({ json: saved });
  });
  await app.open(ready);
  await prompt(page).fill("Keep this request");
  await app.button(send).click();
  await expect(message(page, "Summary complete")).toBeVisible();
  await expect(message(page, "Keep this request")).toBeVisible();
  await expect(prompt(page)).toHaveValue("");
  expect(writes).toHaveLength(1);
  expect(writes[0].turn_id).toMatch(/^[a-f0-9]{32}$/);
  expect(reads).toEqual([writes[0].turn_id]);
  expect(new URL(page.url()).searchParams.get("chat")).toBe(chatId);
});

for (const [stage, warning] of [
  ["changed", "Another turn was added."],
  ["missing", "Could not load the saved turn."],
]) {
  test(
    "the saved turn is " +
      stage +
      " after acceptance and never replaces the user's draft",
    async ({ app, page }) => {
      await prepare({ app, page });
      const submits = [];
      await page.route(submission, (route) => {
        submits.push(route.request().postDataJSON());
        return route.fulfill({
          json: {},
          headers: { "x-playground-chat": chatId },
        });
      });
      await page.route(chatPath, (route) =>
        route.fulfill(
          stage === "missing"
            ? { status: 503, json: error("Try later") }
            : { json: chat() },
        ),
      );
      await app.open(ready);
      await prompt(page).fill("Local draft");
      await app.button(send).click();
      await expect(app.error(warning)).toBeVisible();
      await expect(prompt(page)).toHaveValue("Local draft");
      await expect(message(page, "Summary complete")).toHaveCount(0);
      expect(submits).toHaveLength(1);
    },
  );
}

test("failed background cancellation can be retried without starting another request", async ({
  app,
  page,
}) => {
  await prepare({ app, page });
  const active = chat({
    request: {
      model: targetName,
      input: [{ role: "user", content: "Queued" }],
      background: true,
    },
    response: null,
    status: "running",
  });
  const cancelled = chat({ ...active, status: "cancelled" });
  const writes = [];
  await page.route(chatPath, (route) => route.fulfill({ json: active }));
  await page.route(chatPath + "?number=1", (route) =>
    route.fulfill({ json: writes.length > 1 ? cancelled : active }),
  );
  await page.route(chatPath + "/turns/" + turnId + "/cancel", (route) => {
    writes.push(route.request().method());
    if (writes.length === 1)
      return route.fulfill({ status: 503, json: error("Busy") });
    return route.fulfill({ json: {} });
  });
  await app.open(chatUrl);
  const stop = app.button("Stop generating");
  await stop.click();
  await expect(
    app.error("Could not stop the background response"),
  ).toBeVisible();
  await stop.click();
  await expect(stop).toHaveCount(0);
  await expect(message(page, "Generation stopped.")).toBeVisible();
  await expect(app.error("Could not stop the background response")).toHaveCount(
    0,
    { timeout: 2000 },
  );
  expect(writes).toEqual(["POST", "POST"]);
});

const historyPath = base + "/chats?*";
const link = (page, name) => page.getByRole("link", { name, exact: true });

test("history supports a failed rename, cancel, and a trimmed title in both the list and the chat", async ({
  app,
  page,
}) => {
  await prepare({ app, page });
  const current = chat();
  await page.route(historyPath, (route) =>
    route.fulfill({ json: history(current) }),
  );
  const patches = [];
  await page.route(chatPath, (route) => {
    if (route.request().method() === "GET")
      return route.fulfill({ json: current });
    expect(route.request().method()).toBe("PATCH");
    const { title } = route.request().postDataJSON();
    patches.push(title);
    if (patches.length === 1)
      return route.fulfill({ status: 409, json: error("Name not available") });
    current.chat.title = title;
    return route.fulfill({ status: 204 });
  });
  await app.open(chatUrl);
  await app.button("Chat history").click();
  const edit = app.button("Rename Notebook chat");
  await edit.click();
  const title = page.getByRole("textbox", { name: "Chat name" });
  await title.fill("  ");
  await expect(app.button("Save chat name")).toBeDisabled();
  await title.fill("Draft");
  await app.button("Save chat name").click();
  await expect(app.error("Name not available")).toBeVisible();
  await expect(title).toHaveValue("Draft");
  await app.button("Cancel rename").click();
  await edit.click();
  await expect(title).toHaveValue("Notebook chat");
  await title.fill("  Support notebook  ");
  await app.button("Save chat name").click();
  await expect(app.button("Rename Support notebook")).toBeVisible();
  await app.button("Close history").click();
  await expect(message(page, "Support notebook")).toBeVisible();
  expect(patches).toEqual(["Draft", "Support notebook"]);
});

test("deleting the last chat on an older page returns to newer history after a retry", async ({
  app,
  page,
}) => {
  await prepare({ app, page });
  const recent = chat(),
    older = chat();
  older.chat.id = "e".repeat(32);
  older.chat.title = "Read later";
  older.chat.turns = 3;
  const offsets = [];
  await page.route(historyPath, (route) => {
    const params = new URL(route.request().url()).searchParams;
    const offset = Number(params.get("offset"));
    offsets.push(offset);
    return route.fulfill({
      json: offset
        ? history(older)
        : { ...history(recent), more: offsets.length === 1 },
    });
  });
  let attempts = 0;
  await page.route(base + "/chats/" + older.chat.id, (route) => {
    expect(route.request().method()).toBe("DELETE");
    return ++attempts === 1
      ? route.fulfill({ status: 503, json: error("History busy") })
      : route.fulfill({ status: 204 });
  });
  await app.open(ready);
  await app.button("Chat history").click();
  await expect(app.button("Newer")).toBeDisabled();
  await app.button("Older").click();
  await expect(page.getByText(/3 turns/)).toBeVisible();
  await app.button("Delete Read later?").click();
  await app.button("Delete chat").click();
  await expect(app.error("History busy")).toBeVisible();
  await app.button("Delete chat").click();
  await expect(app.button("Rename Notebook chat")).toBeVisible();
  await expect(app.button("Older")).toHaveCount(0);
  expect(offsets).toEqual([0, 40, 0]);
  expect(attempts).toBe(2);
});

test("an earlier saved turn preserves both neighbours and warns about newer answers when editing", async ({
  app,
  page,
}) => {
  await prepare({ app, page });
  const previous = chat({ number: 2 });
  previous.chat.turns = 3;
  await page.route(chatPath + "?number=2", (route) =>
    route.fulfill({ json: previous }),
  );
  await app.open(chatUrl + "&turn=2");
  const href = "/w/" + app.data.owner + chatUrl + "&turn=";
  await expect(link(page, "Previous turn")).toHaveAttribute("href", href + "1");
  await expect(link(page, "Next turn")).toHaveAttribute("href", href + "3");
  await expect(page.getByText(/keeps later versions/)).toBeVisible();
  await app.button("Edit user message").click();
  await expect(prompt(page)).toHaveValue("Show a summary");
  await expect(message(page, "Summary complete")).toHaveCount(0);
  await expect(link(page, "Discard edits")).toHaveAttribute("href", href + "2");
});

for (const [action, status] of [
  ["Repeat turn", "MISS"],
  ["Regenerate", "REFRESH"],
  ["Send as follow-up", "HIT"],
  [send, "BYPASS"],
]) {
  test(
    action + " respects the saved prompt and cache intent after a " + status,
    async ({ app, page }) => {
      await prepare({ app, page });
      const current = chat({
        cache: { status, reason: status === "BYPASS" ? "request" : null },
      });
      await page.route(chatPath, (route) => route.fulfill({ json: current }));
      const writes = [];
      await page.route(submission, (route) => {
        writes.push(route.request().postDataJSON());
        return route.fulfill({ status: 429, json: error("Rate limited") });
      });
      await app.open(chatUrl);
      await expect(app.button("Repeat turn")).toBeVisible();
      if (action === send || action === "Send as follow-up") {
        await prompt(page).fill("Show a summary");
        await expect(page.getByText(/Send repeats turn 1/)).toBeVisible();
      }
      await app.button(action).click();
      await expect(app.error("Rate limited")).toBeVisible();
      expect(writes).toHaveLength(1);
      const [body] = writes;
      expect(body).toMatchObject({
        head: turnId,
        chat_id: chatId,
        validate_only: false,
      });
      expect(body.bypass_response_cache).toBe(
        action === "Regenerate" ? true : undefined,
      );
      if (action === "Send as follow-up")
        expect(body.request.messages).toEqual([
          { role: "user", content: "Show a summary" },
          { role: "assistant", content: "Summary complete" },
          { role: "user", content: "Show a summary" },
        ]);
      else expect(body.request).toEqual(current.request);
    },
  );
}

test("a failed poll keeps the chat read-only until the saved response becomes available", async ({
  app,
  page,
}) => {
  await prepare({ app, page });
  const active = chat({ status: "running", response: null });
  let refresh = false;
  await page.route(chatPath, (route) => route.fulfill({ json: active }));
  await page.route(chatPath + "?number=1", (route) =>
    route.fulfill(
      refresh ? { json: chat() } : { status: 503, json: error("Unavailable") },
    ),
  );
  await app.open(chatUrl);
  await expect(app.error("Could not refresh this turn")).toBeVisible();
  await expect(prompt(page)).toBeDisabled();
  await expect(app.button("Stop generating")).toHaveCount(0);
  refresh = true;
  await expect(message(page, "Summary complete")).toBeVisible();
  await expect(prompt(page)).toBeEnabled();
  await expect(app.error("Could not refresh this turn")).toHaveCount(0);
});
