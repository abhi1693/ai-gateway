const { test, expect } = require("./screen.cjs");
const { token, error } = require("./app-data.ts");
const {
  chatId,
  chat,
  jobId,
  job,
  result,
  capabilities,
  target,
  targetName,
  history,
  turnId,
} = require("./playground-data.ts");
const base = "**/api/workspace/playground";
const jobs = "**/api/workspace/jobs/" + jobId;
const path = "/playground";
const ready = path + "?target=" + encodeURIComponent(targetName);
const prompt = (page) =>
  page.getByRole("textbox", { name: "Prompt", exact: true });
const message = (page, value) => page.getByText(value, { exact: true });
const send = "Send message";
async function prepare({ app, page }) {
  app.data.tokens = [token()];
  await page.route(base + "/targets?*", (route) =>
    route.fulfill({ json: [target] }),
  );
  await page.route(base + "/capabilities?*", (route) =>
    route.fulfill({ json: capabilities() }),
  );
}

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
