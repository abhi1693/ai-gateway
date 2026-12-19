const assert = require("node:assert/strict");
const trace = "b79d70d7b8ea4455aa85cef97fc08051";
const request = "a4dfd819bda2b37c";
function fixture(now, quota) {
  const job = {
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
  const trend = Array.from({ length: 24 }, (_, i) => {
    const completed = [
        7, 8, 14, 18, 15, 23, 20, 19, 12, 6, 8, 12, 22, 23, 13, 15, 20, 18, 16,
        12, 13, 21, 22, 18,
      ][i],
      failed = i % 5 === 2 ? 1 : 0;
    return {
      start: now - (24 - i) * 3600,
      requests: completed + failed,
      completed,
      failed,
      p95_ms: 3000 + i * 100,
    };
  });
  const total = trend.reduce((n, t) => n + t.requests, 0);
  const current = {
    requests: total,
    completed: total - 5,
    retries: 16,
    recovered: 14,
    failed: 3,
    timed_out: 1,
    cancelled: 1,
    interrupted: 0,
    pending: 2,
    checked: 185,
    invalid: 10,
    unchecked: 2,
    rated: 300,
    accepted: 296,
    p50_ms: 2038,
    p95_ms: 4300,
    p99_ms: 6300,
    p95_router_ms: 43,
    decision_hits: 12,
    lookup_count: 27,
    unknown_usage: 2,
    tokens: 636902,
    cached_input_tokens: 145302,
    reasoning_tokens: 49680,
    classifier_tokens: 1620,
    evaluator_tokens: 670,
    web_operations: 9,
    searches: 7,
    usage_estimate_usd: null,
    tokens_per_accepted: null,
    usd_per_accepted: null,
    calls: total + 37,
    classifiers: 15,
    evaluators: 6,
    unknown_prices: total,
    final_checked: 175,
    final_valid: 175,
    final_unchecked: 2,
    sent: total - 5,
    unobserved_writes: 0,
    outcomes: {
      completed: total - 5,
      failed: 3,
      cancelled: 1,
      deadline: 1,
      interrupted: 0,
    },
  };
  const previous = {
    ...current,
    requests: 310,
    completed: 305,
    rated: 245,
    accepted: 244,
    p95_ms: 4540,
    sent: 305,
    tokens: 574534,
  };
  const changes = (names) =>
    names.map((name, i) => ({
      name,
      current: i
        ? {
            ...current,
            requests: 88,
            tokens: 97420,
            unknown_usage: 0,
            completed: 87,
            accepted: 71,
            rated: 72,
            recovered: 2,
            p95_ms: 2650,
          }
        : {
            ...current,
            requests: total - 88,
            tokens: current.tokens - 97420,
            completed: total - 92,
            accepted: 225,
            rated: 228,
            recovered: 12,
          },
      previous: i
        ? { ...previous, requests: 85, completed: 83, p95_ms: 2400 }
        : { ...previous, requests: 225, completed: 222 },
      warnings: [],
    }));
  const overview = {
    as_of: now,
    start: now - 86400,
    period: "24h",
    mode: "live",
    summarized_hours: 23,
    last_rollup: now - 600,
    available_since: now - 86400 * 5,
    current,
    previous,
    trend,
    targets: changes(["route/studio", "pool/openai"]),
    connections: changes(["personal", "research"]),
    queue: {
      queued: 2,
      running: 1,
      cancelling: 0,
      oldest_seconds: 8,
      overdue: 0,
    },
    capacity: [
      {
        name: "personal",
        pool: "openai",
        active: 2,
        limit: null,
        exhausted: false,
        quota,
      },
      {
        name: "lab",
        pool: null,
        active: 0,
        limit: 8,
        quota: null,
        exhausted: null,
      },
    ],
    exhausted_pools: [],
    resets: [],
    projects: { _personal: 2 },
    project_limits: { _personal: 4, editorial: 4 },
    latency: {
      "outcome.completed": {
        samples: total - 5,
        p50_ms: 2038,
        p95_ms: 4300,
        p99_ms: 6300,
      },
      "phase.ranking": { samples: total, p50_ms: 4, p95_ms: 7, p99_ms: 17 },
    },
  };
  return (r, url) => {
    const suffix = url.pathname.slice("/api/workspace/monitoring".length);
    const params = url.searchParams;
    if (!suffix)
      return r.fulfill({
        json:
          params.get("mode") === "evaluation"
            ? {
                ...overview,
                mode: "evaluation",
                current: { ...current, requests: 0, pending: 0 },
              }
            : { ...overview, period: params.get("period") ?? "24h" },
      });
    if (suffix === "/requests/" + trace) return r.fulfill({ json: detail });
    if (suffix === "/requests")
      return r.fulfill({
        json: {
          as_of: now,
          items: params.has("cursor")
            ? []
            : [
                job,
                {
                  ...job,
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
  await link("Monitoring").click();
  await snap("monitoring", text("Finished requests"));
  assert.match(
    await link("Recovered").getAttribute("href"),
    /outcome=recovered/,
  );
  await text("Latency by outcome and phase").click();
  await text("Phase · ranking").waitFor();
  await p.getByLabel("Group results by").selectOption("connections");
  await p.getByRole("link", { name: "Requests for personal" }).waitFor();
  await link("View requests").click();
  await snap(
    "requests",
    p.locator(".job-status").filter({ hasText: "Recovered" }).first(),
  );
  await p.getByLabel("Requested target").selectOption("route/studio");
  await text("More filters").click();
  await p.getByLabel("Workspace revision").fill("4");
  await p
    .getByRole("combobox", { name: "API token", exact: true })
    .selectOption("notebook");
  await p.getByLabel("Minimum duration (ms)").fill("350");
  await button("Apply filters").click();
  await p.waitForURL(/min_ms=350/);
  assert.equal(new URL(p.url()).searchParams.get("revision"), "4");
  assert.equal(new URL(p.url()).searchParams.get("token_id"), "notebook");
  assert(!p.url().includes("Research"));
  await link("Open trace " + trace).click();
  await snap("trace", p.getByText(/Schema mismatch/));
  await text("Rejected").waitFor();
  await text("3,620").waitFor();
  await link("Back to requests").click();
  await p.getByLabel("Minimum duration (ms)").waitFor();
  assert.equal(await p.getByLabel("Minimum duration (ms)").inputValue(), "350");
  await link("Older requests").click();
  await p.getByText(/No matching requests/).waitFor();
  assert.equal(new URL(p.url()).searchParams.get("target"), "route/studio");
  const input = p.getByLabel("Trace or request ID");
  await input.fill(trace);
  await input.press("Enter");
  await text("Timeline").waitFor();
  await go("/monitoring");
  await p
    .getByRole("combobox", { name: "Traffic", exact: true })
    .selectOption("evaluation");
  await button("Apply").click();
  await snap("monitoring-empty", text("No evaluations in this period"));
  await input.fill(request);
  await input.press("Enter");
  await p.waitForURL(/request_id=/);
  assert.equal(new URL(p.url()).searchParams.get("request_id"), request);
  assert.equal(new URL(p.url()).searchParams.get("mode"), "evaluation");
  await go("/monitoring/requests/" + "f".repeat(32));
  await p.getByText(/This trace is unavailable/).waitFor();
}
module.exports = { fixture, check };
