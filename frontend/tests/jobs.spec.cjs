const { test, expect } = require("./screen.cjs");
const { choose } = require("./combobox.cjs");
const { token, error } = require("./app-data.ts");
const { job, jobId, result } = require("./playground-data.ts");
const { child, jobs, providerFailure } = require("./job-data.ts");
const list = "/jobs";
const base = "**/api/workspace" + list;
const record = base + "/" + jobId;
const detail = list + "/" + jobId;
const resultPath = record + "/result";
const trace = "e".repeat(32);
const ref = jobId.slice(0, 8);
const restart = "Restart job";
const restartTitle = restart + " " + ref + "?";
const cancel = "Cancel job";
const cancelTitle = cancel + " " + ref + "?";
const erase = "Erase result";
const link = (page, name) => page.getByRole("link", { name, exact: true });
const combo = (page, name) =>
  page.getByRole("combobox", { name, exact: typeof name === "string" });
const text = (page, value) => page.getByText(value, { exact: true });
const prefix = (app) => "/w/" + app.data.owner;

async function open({ app, page }, data) {
  await page.route(record, (route) => route.fulfill({ json: data }));
  await app.open(detail);
  await expect(page.getByRole("textbox", { name: "Job ID" })).toHaveValue(
    jobId,
  );
}

for (const [status, code, description] of [
  ["queued", null, "Waiting for capacity."],
  ["running", null, "You can leave this page"],
  ["interrupted", null, "The outcome is unknown."],
  ["expired", "job_queue_timeout", "reached its start deadline"],
  ["expired", null, "saved response expired or was erased"],
  ["failed", "codex_image_unavailable", "Check image generation access"],
  ["failed", "provider_unavailable", "The provider returned an error."],
  [
    "failed",
    "workspace_changed",
    "Check the API token and workspace settings.",
  ],
  ["failed", "invalid_api_key", "Access changed before the job completed."],
  ["failed", "invalid_request", "No response was saved."],
]) {
  test(
    "a " +
      status +
      " job explains " +
      (code ?? "its current state") +
      " and only offers valid actions",
    async ({ app, page }) => {
      const waiting = ["queued", "running"].includes(status);
      const row = job({
        status,
        error_code: code,
        http_status: code === "provider_unavailable" ? 502 : null,
        provider_status: null,
        finished_at: waiting ? null : job().finished_at,
        started_at:
          status === "queued" || code === "job_queue_timeout"
            ? null
            : job().started_at,
        input_available: false,
      });
      await open({ app, page }, row);
      await expect(page.getByText(description)).toBeVisible();
      const start = link(page, "Restart job " + ref + " with new input");
      if (waiting) {
        await expect(app.button(cancelTitle)).toBeEnabled();
        await expect(start).toHaveCount(0);
      } else {
        await expect(start).toHaveAttribute(
          "href",
          prefix(app) + "/playground?restart=" + jobId,
        );
        await expect(app.button(cancelTitle)).toHaveCount(0);
      }
      await expect(app.button("Erase result for " + ref + "?")).toHaveCount(0);
    },
  );
}

test("provider errors preserve actionable details but a revoked token and its trace are no longer links", async ({
  app,
  page,
}) => {
  app.data.tokens = [token({ status: "paused", policy: { paused: true } })];
  await open(
    { app, page },
    job({
      status: "failed",
      error_code: "invalid_request",
      target: null,
      token_name: null,
      trace_id: trace,
      batch: true,
      http_status: 422,
      provider_status: 400,
      provider_hint: "Adjust sampling",
      provider_error: providerFailure,
    }),
  );
  await expect(text(page, "Unknown target")).toBeVisible();
  await expect(
    page.getByRole("alert").filter({ hasText: "Adjust sampling" }),
  ).toContainText(
    "Provider HTTP 400 · Gateway HTTP 422 · invalid_request · invalid_value · temperature",
  );
  await expect(
    page.getByRole("textbox", { name: "Provider request ID" }),
  ).toHaveValue("request-at-origin");
  await expect(text(page, "OpenAI Batch")).toBeVisible();
  await expect(text(page, "Revoked · notebook")).toBeVisible();
  await expect(text(page, trace)).toBeVisible();
  await expect(link(page, trace.slice(0, 8))).toHaveCount(0);
  await expect(
    link(page, "Set up an API token to restart this job"),
  ).toHaveAttribute("href", prefix(app) + "/tokens");
});

test("job lookup retries transient errors, then sends a missing job back to its list", async ({
  app,
  page,
}) => {
  let reads = 0;
  await page.route(record, (route) =>
    route.fulfill(
      ++reads === 1
        ? { status: 503, json: error("Jobs unavailable") }
        : { status: 404, json: error("No such job") },
    ),
  );
  await app.open(detail);
  await expect(app.error("Jobs unavailable")).toBeVisible();
  await app.button("Try again").click();
  await expect(link(page, "Back to list")).toHaveAttribute(
    "href",
    prefix(app) + list,
  );
  await expect(page.getByText("Record unavailable")).toBeVisible();
  await expect(app.button("Try again")).toHaveCount(0);
  expect(reads).toBe(2);
});

for (const [status, next, notice] of [
  ["queued", "cancelled", "Job cancelled."],
  ["running", "cancelling", "Job cancellation requested."],
]) {
  test(
    "cancelling a " + status + " job updates the live status only on success",
    async ({ app, page }) => {
      const calls = [];
      let state = job({ status, finished_at: null, target: null });
      await page.route(record, (route) => route.fulfill({ json: state }));
      await page.route(record + "/cancel", (route) => {
        calls.push(route.request().method());
        if (calls.length === 1)
          return route.fulfill({ status: 409, json: error("Job changed") });
        state = job({ ...state, status: next });
        return route.fulfill({ json: state });
      });
      await app.open(detail);
      await app.button(cancelTitle).click();
      await expect(page.getByText(/may still incur charges/)).toContainText(
        jobId,
      );
      await app.button("Keep job").click();
      expect(calls).toHaveLength(0);
      await app.button(cancelTitle).click();
      await app.button(cancel).click();
      await expect(app.error("Job changed")).toBeVisible();
      await app.button(cancel).click();
      await expect(text(page, notice)).toBeVisible();
      await expect(
        text(
          page,
          next === "cancelled"
            ? "No response was saved."
            : "Waiting for the job to stop.",
        ),
      ).toBeVisible();
      await expect(app.button(cancelTitle)).toHaveCount(0);
      expect(calls).toEqual(["POST", "POST"]);
    },
  );
}

test("a restart reuses its idempotency key on retry and changes it when the account or processing mode changes", async ({
  app,
  page,
}) => {
  app.data.tokens = [token(), token({ id: "second", name: "Secondary" })];
  const requests = [];
  await page.route(record + "/restart", (route) => {
    requests.push(route.request().postDataJSON());
    if (requests.length < 4)
      return route.fulfill({
        status: 503,
        json: error("Restart unavailable " + requests.length),
      });
    return route.fulfill({ json: child });
  });
  await page.route(base + "/" + child.id, (route) =>
    route.fulfill({
      json: job({
        id: child.id,
        restart_of: jobId,
        status: "queued",
        batch: true,
        token_id: "second",
        token_name: "Secondary",
      }),
    }),
  );
  await open({ app, page }, job({ status: "interrupted", trace_id: trace }));
  await expect(link(page, trace.slice(0, 8))).toHaveAttribute(
    "href",
    prefix(app) + "/logs/" + trace,
  );
  await app.button(restartTitle).click();
  for (let n = 1; n < 4; n++) {
    if (n === 3) await choose(combo(page, "API token"), "second");
    await app.button(restart).click();
    await expect(app.error("Restart unavailable " + n)).toBeVisible();
  }
  await choose(combo(page, "Processing"), "batch");
  await app.button(restart).click();
  await expect(page).toHaveURL(new RegExp("/jobs/" + child.id + "$"));
  await expect(link(page, ref)).toHaveAttribute("href", prefix(app) + detail);
  await expect(text(page, "Job submitted for restart.")).toBeVisible();
  expect(requests).toHaveLength(4);
  expect(requests[0]).toEqual({
    token_id: "notebook",
    revision: 7,
    idempotency_key: expect.stringMatching(/^[a-f0-9]{32}$/),
  });
  expect(requests[1]).toEqual(requests[0]);
  expect(requests[2].token_id).toBe("second");
  expect(requests[3]).toMatchObject({
    token_id: "second",
    batch: true,
    revision: 7,
  });
  expect(new Set(requests.map((item) => item.idempotency_key)).size).toBe(3);
});

test("a revoked original token must be replaced before restarting a batch as a standard job", async ({
  app,
  page,
}) => {
  app.data.tokens = [token({ id: "replacement", name: "Replacement" })];
  const calls = [];
  await page.route(record + "/restart", (route) => {
    calls.push(route.request().postDataJSON());
    return route.fulfill({ status: 409, json: error("The workspace changed") });
  });
  await open(
    { app, page },
    job({ status: "cancelled", token_name: null, batch: true, target: null }),
  );
  await app.button(restartTitle).click();
  await app.button(restart).click();
  await expect(app.error("Choose an active API token.")).toBeVisible();
  expect(calls).toHaveLength(0);
  await choose(combo(page, /original token is unavailable/), "replacement");
  await choose(combo(page, "Processing"), "standard");
  await app.button(restart).click();
  await expect(app.error("The workspace changed")).toBeVisible();
  expect(calls).toMatchObject([
    { token_id: "replacement", batch: false, revision: 7 },
  ]);
  await expect(page).toHaveURL(new RegExp(detail + "$"));
});

test("a completed job fetches the saved answer again after a timeout and erases it only after confirmation", async ({
  app,
  page,
}) => {
  app.data.tokens = [token()];
  const methods = [];
  const payload = result({
    web_search_calls: 3,
    web_operations: { openPage: 2 },
  });
  await page.route(resultPath, (route) => {
    const method = route.request().method();
    methods.push(method);
    if (methods.length === 1) return route.abort("timedout");
    if (method === "DELETE")
      return route.fulfill({ json: job({ status: "expired" }) });
    return route.fulfill({ json: payload });
  });
  await open({ app, page }, job());
  await expect(app.error("Could not reach AI Gateway")).toBeVisible();
  await app.button("Try again").click();
  await expect(text(page, "A sequence of events")).toBeVisible();
  await expect(text(page, "Web searches · 3")).toBeVisible();
  await expect(text(page, "Pages opened · 2")).toBeVisible();
  await expect(link(page, "Continue in Playground")).toHaveAttribute(
    "href",
    prefix(app) + "/playground?job=" + jobId,
  );
  await choose(combo(page, "Result format"), "json");
  const raw = page.getByRole("textbox", { name: "Full response" });
  expect(JSON.parse(await raw.inputValue())).toEqual(payload);
  await expect(raw).not.toBeEditable();
  const title = "Erase result for " + ref + "?";
  await app.button(title).click();
  await expect(
    page.getByText(/encrypted request remains available/),
  ).toBeVisible();
  await app.button("Keep result").click();
  await expect(raw).toBeVisible();
  expect(methods).toEqual(["GET", "GET"]);
  await app.button(title).click();
  await app.button(erase).click();
  await expect(text(page, "Job result erased.")).toBeVisible();
  await expect(raw).toHaveCount(0);
  await expect(link(page, "Continue in Playground")).toHaveCount(0);
  await expect(
    text(page, "The saved response expired or was erased."),
  ).toBeVisible();
  await app.button(restartTitle).click();
  await expect(page.getByText(/This job will use/)).toContainText("Notebook");
  expect(methods).toEqual(["GET", "GET", "DELETE"]);
});

test("a result expires on the server clock even before the next status refresh", async ({
  app,
  page,
}) => {
  await page.clock.install();
  const row = job();
  const reads = [];
  await page.route(resultPath, (route) => {
    reads.push(route.request().method());
    return route.fulfill({ json: result() });
  });
  await open({ app, page }, { ...row, expires_at: row.as_of + 5 });
  await expect(text(page, "A sequence of events")).toBeVisible();
  await page.clock.fastForward(5100);
  await expect(text(page, "The saved response has expired.")).toBeVisible();
  await expect(text(page, "A sequence of events")).toHaveCount(0);
  await expect(link(page, "Reuse prompt")).toHaveCount(0);
  expect(reads).toEqual(["GET"]);
});

for (const [format, request, expected] of [
  ["auto", "Make a video of a leaf", "choose a video model to generate an MP4"],
  [
    "auto",
    "Create a PDF of this list",
    "select an output format to require a downloadable file",
  ],
  ["mp4", "Make a video of a leaf", "Previous export"],
]) {
  test(
    "text returned for " +
      request +
      " explains the " +
      format +
      " result and keeps the original input",
    async ({ app, page }) => {
      const payload = result({
        requested_output: format,
        input_messages: [{ role: "user", content: request }],
      });
      await page.route(resultPath, (route) => route.fulfill({ json: payload }));
      await open({ app, page }, job({ expires_at: null }));
      await expect(page.getByText(expected)).toBeVisible();
      await expect(link(page, "Reuse prompt")).toHaveAttribute(
        "href",
        prefix(app) + "/playground?from=" + jobId,
      );
      await expect(link(page, "Continue in Playground")).toHaveCount(
        format === "auto" ? 1 : 0,
      );
      await expect(
        link(page, "Set up an API token to restart this job"),
      ).toHaveAttribute("href", prefix(app) + "/tokens/add");
    },
  );
}

test("a result without messages is available as raw JSON without inventing a follow-up", async ({
  app,
  page,
}) => {
  const payload = result({
    input_messages: [],
    choices: [],
    requested_output: "text",
  });
  await page.route(resultPath, (route) => route.fulfill({ json: payload }));
  await open({ app, page }, job({ input_available: false }));
  const raw = page.getByRole("textbox", { name: "Full response" });
  await expect(raw).toBeVisible();
  expect(JSON.parse(await raw.inputValue())).toEqual(payload);
  await expect(combo(page, "Result format")).toHaveCount(0);
  await expect(link(page, "Reuse prompt")).toHaveCount(0);
  await expect(link(page, "Continue in Playground")).toHaveCount(0);
  await app.button("Erase result for " + ref + "?").click();
  await expect(
    page.getByText(/encrypted request remains available/),
  ).toHaveCount(0);
});

const collection = base + "?*";
const query = (route) =>
  Object.fromEntries(new URL(route.request().url()).searchParams);

test("the job list recovers when the trailing page disappears and changing filters resets pagination", async ({
  app,
  page,
}) => {
  app.data.tokens = [token()];
  const reads = [];
  const recent = job({
    status: "running",
    target: null,
    finished_at: null,
    batch: true,
  });
  const older = job({
    id: child.id,
    status: "expired",
    input_available: false,
  });
  let shrunk = false;
  await page.route(collection, (route) => {
    const params = query(route);
    reads.push(params);
    if (params.page === "2") {
      shrunk = true;
      return route.fulfill({ json: jobs([], { running: 1 }) });
    }
    if (params.token_id) return route.fulfill({ json: jobs([older]) });
    return route.fulfill({
      json: jobs([recent], { running: shrunk ? 1 : 11 }),
    });
  });
  await app.open(list);
  await expect(page.getByText(/10 of 11/)).toBeVisible();
  await expect(page.getByText(/Unknown target/)).toContainText("Batch");
  await app.button("Next page").click();
  await expect(page.getByText(/1 of 1$/)).toBeVisible();
  expect(reads.slice(0, 3).map((row) => row.page)).toEqual(["1", "2", "1"]);
  await choose(combo(page, "Rows per page"), "25");
  await expect.poll(() => reads.at(-1).limit).toBe("25");
  await choose(combo(page, "API token"), "notebook");
  await expect(
    link(page, "Restart job " + child.id.slice(0, 8) + " with new input"),
  ).toHaveAttribute("href", prefix(app) + "/playground?restart=" + child.id);
  expect(reads.at(-1)).toEqual({
    page: "1",
    limit: "25",
    token_id: "notebook",
  });
  await page
    .getByRole("searchbox", { name: "Search jobs" })
    .fill("   personal/astra   ");
  await expect
    .poll(() => reads.at(-1))
    .toEqual({
      page: "1",
      limit: "25",
      token_id: "notebook",
      q: "personal/astra",
    });
});

test("cancelling from the active filter refreshes server counts and removes the completed row", async ({
  app,
  page,
}) => {
  app.data.tokens = [token()];
  const running = job({
    status: "running",
    finished_at: null,
    started_at: null,
  });
  const finished = job({ ...running, status: "cancelled" });
  let done = false;
  await page.route(collection, (route) => {
    const { status } = query(route);
    if (!done) return route.fulfill({ json: jobs([running]) });
    return route.fulfill({
      json: jobs(status === "active" ? [] : [finished], { cancelled: 1 }),
    });
  });
  await page.route(record + "/cancel", (route) => {
    done = true;
    return route.fulfill({ json: finished });
  });
  await app.open(list);
  await choose(combo(page, "Job status"), "active");
  await expect(combo(page, "Job status")).toHaveValue("Active (1)");
  await app.button(cancelTitle).click();
  await app.button(cancel).click();
  await expect(text(page, "No jobs match these filters.")).toBeVisible();
  await expect(combo(page, "Job status")).toHaveValue("Active (0)");
  await expect(app.button(cancelTitle)).toHaveCount(0);
  await choose(combo(page, "Job status"), "cancelled");
  await expect(text(page, "Cancelled")).toBeVisible();
  await expect(app.button(restartTitle)).toBeVisible();
});

test("job history distinguishes an empty account from a server error and never loads an invalid id", async ({
  app,
  page,
}) => {
  const reads = [];
  await page.route(collection, (route) => {
    reads.push(query(route));
    return route.fulfill(
      reads.length === 1
        ? { json: jobs([]) }
        : { status: 403, json: error("Jobs access revoked") },
    );
  });
  await app.open(list);
  await expect(
    page.getByText("No background jobs yet.", { exact: false }),
  ).toBeVisible();
  await app.open(list);
  await expect(
    page.getByRole("alert").filter({ hasText: "Jobs access revoked" }),
  ).toBeVisible();
  await app.open(list + "/invalid");
  await expect(text(page, "Record unavailable")).toBeVisible();
  await expect(link(page, "Back to list")).toHaveAttribute(
    "href",
    prefix(app) + list,
  );
  expect(reads).toHaveLength(2);
});

test("when a queued job finishes while cancellation is pending its saved answer wins", async ({
  app,
  page,
}) => {
  const time = job().created_at;
  await page.route(record + "/cancel", (route) =>
    route.fulfill({
      json: job({ created_at: time - 7200, finished_at: time + 60 }),
    }),
  );
  await page.route(resultPath, (route) => route.fulfill({ json: result() }));
  await open(
    { app, page },
    job({ status: "queued", started_at: null, finished_at: null }),
  );
  await app.button(cancelTitle).click();
  await app.button(cancel).click();
  await expect(text(page, "A sequence of events")).toBeVisible();
  await expect(text(page, "Job cancelled.")).toHaveCount(0);
  await expect(text(page, "2 h 1 min")).toBeVisible();
  await expect(app.button(cancelTitle)).toHaveCount(0);
});

test("a job result that expires during download leaves the job history available", async ({
  app,
  page,
}) => {
  await page.route(resultPath, (route) =>
    route.fulfill({ status: 410, json: error("Saved response expired") }),
  );
  await open({ app, page }, job({ input_available: false }));
  await expect(
    page.getByRole("alert").filter({ hasText: "Saved response expired" }),
  ).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Job ID" })).toHaveValue(
    jobId,
  );
  await expect(
    link(page, "Restart job " + ref + " with new input"),
  ).toBeVisible();
  await expect(link(page, "Reuse prompt")).toHaveCount(0);
});
