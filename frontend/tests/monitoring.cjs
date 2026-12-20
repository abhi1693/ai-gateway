const { choose: pickOption } = require("./combobox.cjs");
const assert = require("node:assert/strict");
const trace = "b79d70d7b8ea4455aa85cef97fc08051";
const request = "a4dfd819bda2b37c";
function fixture(now) {
  const job = {
    workspace_id: "0123456789abcdef0123456789abcdef",
    input_tokens: 1300,
    output_tokens: 2320,
    trace_id: trace,
    request_id: request,
    created: now - 300,
    requested: "route/studio",
    token_id: "notebook",
    token_label: "Research notebook",
    policy_id: "f5c03a89dc01c324",
    revision: 4,
    variant: "candidate",
    evaluation: false,
    outcome: "completed",
    status: 200,
    http_status: 200,
    sent: true,
    streaming: false,
    queue_wait_ms: null,
    model: "gpt-6.3-astra",
    connection: "personal",
    effort: "high",
    duration_ms: 3850,
    tokens: 3620,
    estimated_usd: null,
    attempts: 2,
    retries: 1,
    validation: "passed",
    accepted: false,
    reason: "incomplete",
    error: null,
  };
  const calls = [
    {
      role: "classifier",
      model: "jev-v1",
      connection: "decisions",
      tokens: 120,
      start_ms: 35,
      duration_ms: 100,
      validation: null,
    },
    {
      role: "answer",
      model: "gpt-6.1-terra",
      connection: "research",
      tokens: 1400,
      start_ms: 150,
      duration_ms: 1460,
      validation: "schema_mismatch",
    },
    {
      role: "answer",
      model: job.model,
      connection: job.connection,
      tokens: 2100,
      start_ms: 1635,
      duration_ms: 2200,
      validation: "passed",
    },
  ].map((c, i) => ({
    ...c,
    first_token_ms: [22, 260, 280][i],
    status: 200,
    dispatched: true,
    success: i !== 1,
    estimated_usd: null,
    searches: 0,
    web_operations: 0,
  }));
  const detail = {
    job,
    phases: [
      ["authorization", 0, 6],
      ["catalog", 6, 10],
      ["admission", 16, 18],
      ["classification", 35, 100],
      ["ranking", 136, 13],
      ["validation", 1610, 25],
      ["validation", 3835, 5],
      ["settlement", 3840, 9],
      ["delivery", 3849, 1],
    ].map(([name, start_ms, duration_ms]) => ({ name, start_ms, duration_ms })),
    calls,
    decision_cache: "miss",
    strategy: "intent",
    task_rule: false,
    first_output_ms: 3850,
    recommendation:
      "Review the caller's rejection reason and its application checks before changing the route.",
  };
  return (r, url, empty) => {
    const suffix = url.pathname.slice("/api/workspace".length);
    const params = url.searchParams;
    if (suffix === "/activity") {
      const current = {
        requests: empty ? 0 : 1,
        completed: empty ? 0 : 1,
        calls: empty ? 0 : calls.length,
        tokens: empty ? 0 : job.tokens,
        reported: empty ? 0 : calls.length,
        input_tokens: empty ? 0 : job.input_tokens,
        output_tokens: empty ? 0 : job.output_tokens,
        decision_hits: 0,
        lookups: empty ? 0 : 1,
        retries: empty ? 0 : job.retries,
        estimated_usd: null,
        priced: 0,
        subscriptions: empty ? 0 : 1,
        cache_input: 0,
        cached_tokens: 0,
      };
      const trend = [{ ...current, start: now - 300 }];
      return r.fulfill({
        json: {
          as_of: now,
          start: now - 3600,
          current,
          previous: null,
          trend,
          workspaces: [],
          models: [{ ...current, id: job.model, name: job.model, trend }],
          model_totals: [{ ...current, name: job.model }],
          tokens: [{ ...current, id: job.token_id, name: job.token_label }],
        },
      });
    }
    if (suffix === "/logs/choices")
      return r.fulfill({
        json: {
          targets: ["route/studio"],
          connections: ["personal"],
          pools: ["team"],
          models: [job.model],
        },
      });
    if (suffix === "/logs/" + trace) return r.fulfill({ json: detail });
    if (suffix === "/logs")
      return r.fulfill({
        json: {
          as_of: now,
          items: params.has("cursor")
            ? []
            : [
                { ...job, calls },
                {
                  ...job,
                  calls: [],
                  trace_id: "1".repeat(32),
                  attempts: 1,
                  retries: 0,
                  outcome: "failed",
                  validation: null,
                  error: "upstream_timeout",
                  accepted: null,
                  reason: null,
                },
              ],
          next_cursor: params.has("cursor") ? null : "1".repeat(32),
        },
      });
    return r.fulfill({ status: 404, json: { detail: "Execution not found" } });
  };
}
async function check(p, { go, link, button, text, snap, width }) {
  if (width <= 900) await button("Open menu").click();
  await link("Overview").click();
  const breakdown = p.locator("#model-activity");
  await snap("overview-models", breakdown.getByRole("table"));
  const positions = await breakdown
    .locator(".pager button")
    .evaluateAll((buttons) =>
      buttons.map((b) => b.getBoundingClientRect().top),
    );
  assert.equal(positions.length, 2);
  assert.equal(positions[0], positions[1], "Keep model page controls together");
  for (const tab of ["Provider health", "Diagnostics", "Explore"])
    assert.equal(await button(tab).count(), 0);
  await button("Trends").click();
  await snap("overview-trends", text("Request outcomes"));
  assert.equal(await p.getByText(/NaN/).count(), 0);
  await button("Summary").click();
  await link("View logs").click();
  await snap(
    "requests",
    p.locator(".job-status").filter({ hasText: "Recovered" }).first(),
  );
  await p.locator(".log-filters summary").first().click();
  await pickOption(p.getByLabel("Requested target"), "route/studio");
  await text("More filters").click();
  await p.getByLabel("Workspace revision").fill("4");
  await pickOption(
    p.getByRole("combobox", { name: "API token", exact: true }),
    "notebook",
  );
  await p.getByLabel("Minimum duration (ms)").fill("350");
  await button("Apply filters").click();
  await p.waitForURL(/min_ms=350/);
  assert.equal(new URL(p.url()).searchParams.get("revision"), "4");
  assert.equal(new URL(p.url()).searchParams.get("token_id"), "notebook");
  assert(!p.url().includes("Research"));
  await link("Open trace " + trace).click();
  await link("Open full details").click();
  await snap("trace", p.getByText(/Schema mismatch/));
  await text("Rejected").waitFor();
  await text("3,620").waitFor();
  await link("Back to logs").click();
  await p.getByLabel("Minimum duration (ms)").waitFor();
  assert.equal(await p.getByLabel("Minimum duration (ms)").inputValue(), "350");
  await link("Older requests").click();
  await p.getByText(/No matching requests/).waitFor();
  assert.equal(new URL(p.url()).searchParams.get("target"), "route/studio");
  const input = p.getByLabel("Trace or request ID");
  await input.fill(trace);
  await input.press("Enter");
  await text("Timeline").waitFor();
  await go("/logs?mode=evaluation");
  await snap("evaluation-logs", link("Exit evaluations"));
  await input.fill(request);
  await input.press("Enter");
  await p.waitForURL(/request_id=/);
  assert.equal(new URL(p.url()).searchParams.get("request_id"), request);
  assert.equal(new URL(p.url()).searchParams.get("mode"), "evaluation");
  await go("/logs/" + "f".repeat(32));
  await p.getByText(/This trace is unavailable/).waitFor();
}
module.exports = { fixture, check };
