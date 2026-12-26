const { choose: pickOption } = require("./combobox.cjs");
// Run against the static Next export. All browser requests are answered in memory.
const monitoring = require("./monitoring.cjs");
const checkTables = require("./table.cjs");
const checkAliasEditor = require("./alias-editor.cjs");
const checkPageSpacing = require("./page-spacing.cjs");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const root = path.resolve(__dirname, "../out");
const dest = path.resolve(
  process.env.WORKSPACE_ARTIFACTS ||
    require("node:os").tmpdir() + "/ai-gateway-workspace",
);
const origin = "https://router.invalid";
const now = Date.parse("2026-12-18T10:30:00Z") / 1000;
const id = "gpt-6.3-astra";
const key = Buffer.from(JSON.stringify(["personal", id])).toString("base64url");
const modelUrl = (account, name) =>
  "/models/" +
  Buffer.from(JSON.stringify([account, name])).toString("base64url");
const longModel = "vendor/collection/" + "a".repeat(80) + ":latest";
const catalog = [
  ["openai", "OpenAI", ["oauth", "api_key"], "https://api.openai.com/v1"],
  [
    "gemini",
    "Google Gemini",
    ["oauth", "api_key"],
    "https://generativelanguage.googleapis.com/v1beta/openai",
  ],
  ["xai", "xAI (Grok)", ["oauth", "api_key"], "https://api.x.ai/v1"],
  ["typesafe", "TypeSafe", ["api_key"], "https://api.typesafe.ai/v1"],
  ["groq", "Groq", ["api_key"], "https://api.groq.com/openai/v1"],
  ["ollama", "Ollama", ["keyless", "api_key"], null, true],
  [
    "vllm",
    "vLLM",
    ["keyless", "api_key"],
    "https://inference.internal/v1",
    true,
  ],
].map(([id, name, methods, base_url, local = false]) => ({
  id,
  name,
  methods,
  icon: id,
  profile:
    id === "groq"
      ? {
          kind: "host",
          description: "Inference for language and speech models.",
          docs: "https://docs.example.org/models",
          homepage: "https://example.org",
          status: "https://status.example.org",
        }
      : null,
  base_url,
  local,
}));
function connection(provider_id) {
  const p = catalog.find((c) => c.id === provider_id);
  return {
    provider_name: p.name,
    provider_id,
    has_key: !p.local,
    oauth: null,
    base_url: p.base_url || "https://inference.internal:11434/v1",
    concurrency: 8,
  };
}
const empty = {
  owner: "0123456789abcdef0123456789abcdef",
  csrf_token: "synthetic",
  revision: 1,
  providers: {},
  provider_catalog: catalog,
  managed_accounts: [],
  subscriptions: [],
  quota_caps: {},
  quota_tracking: {},
  features: {},
  feature_defaults: {
    streaming: true,
    web_search: true,
    structured_output: true,
    reasoning_effort: true,
    image_generation: true,
    image_editing: true,
    image_mask: true,
    image_references: true,
  },
  projects: {},
  native_projects: [],
  pins: {},
  aliases: {},
  codex: false,
  rules: {},
  disabled: {},
  tokens: [],
};
const prefix = "/w/" + empty.owner;
function fixture() {
  return {
    ...empty,
    codex: true,
    subscriptions: ["personal", "research"],
    quota_caps: { personal: {}, research: {} },
    providers: {
      lab: connection("ollama"),
      east: connection("groq"),
      west: connection("groq"),
    },
    projects: { editorial: ["codex", "lab"] },
    aliases: {
      openai: {
        strategy: "round_robin",
        published: false,
        targets: ["personal", "research"].map((connection) => ({
          connection,
          catalog: true,
        })),
        web_search: "deny",
      },
    },
    features: { personal: { defaults: { web_search: true } } },
    rules: { personal: { [id]: true }, research: { [id]: false } },
    disabled: { research: [id] },
    tokens: ["Research notebook", "Local evaluation"].map((name, i) => ({
      id: i ? "local" : "notebook",
      name,
      project: "_personal",
      created: now - 604800,
      last_used: now - 500,
      pending: false,
      status: i ? "paused" : "active",
      policy: {
        period: "month",
        connections: i ? null : ["codex/personal"],
        models: i ? null : [id],
        paused: !!i,
        budget: 500000,
        rpm: 30,
      },
      requests: 52,
      used: 136000,
      unreported: 0,
    })),
  };
}
function fixtureModel(provider) {
  if (provider === "decisions") return "jev-latest";
  if (provider === "lab") return "qwen3:8b";
  if (provider === "openai") return id;
  return "openai/gpt-oss-120b";
}

function models(data) {
  return [
    ...data.subscriptions.map((n) => ({
      source: "codex/" + n,
      defaults: [id],
      insights: {
        [id]: {
          subscription: true,
          values: { context: 128000, reasoning: true },
          sources: { context: "Provider", reasoning: "Registry" },
          times: { Provider: now, Registry: now },
          stale: [],
          overrides: {},
          endpoints: {
            "External comparison": { latency_p50: 0.25, uptime_30m: 99.8 },
          },
          windows: {
            "24h": {
              requests: 40,
              success_pct: 95,
              duration_ms: 2350,
              first_ms: 410,
              output_per_second: 42.3,
              limited: 2,
              timeouts: 0,
            },
          },
        },
      },
      models: {
        [id]: n === "research" ? "disabled" : "default",
        "gpt-5.4": "listed",
      },
    })),
    ...Object.keys(data.providers).map((n) => ({
      source: "provider/" + n,
      ...(n === "east" && {
        insights: {
          "openai/gpt-oss-120b": {
            subscription: false,
            values: { request_usd: 0.003 },
            sources: { request_usd: "genai-prices" },
            times: { "genai-prices": now },
            public_prices: {
              source: "genai-prices",
              expires: now + 21600,
              rates: [
                { direction: "input", usd: 1, max_context: 5000 },
                { direction: "input", usd: 2, min_context: 5001 },
                { direction: "output", usd: 2, max_context: 5000 },
                { direction: "output", usd: 3, min_context: 5001 },
                { direction: "output", usd: 4, tier: "priority" },
                { direction: "request", unit: "request", usd: 0.003 },
              ],
            },
            overrides: {},
            stale: [],
            endpoints: {},
            windows: {},
          },
        },
      }),
      ...(n === "lab" && {
        insights: {
          "tinyllama:latest": {
            subscription: false,
            values: {},
            sources: {},
            times: { Provider: now },
            overrides: {},
            stale: [],
            endpoints: {},
            windows: {},
          },
        },
      }),
      models: {
        ...(n === "lab" && {
          "tinyllama:latest": "listed",
          [longModel]: "listed",
        }),
        [fixtureModel(n)]: "listed",
      },
    })),
  ];
}
function usage(sub) {
  const day = { requests: 7, tokens: 9543, unreported: 0 };
  if (!sub)
    return {
      subscription: false,
      day: { requests: 0, tokens: 0, unreported: 0 },
      month: { requests: 0, tokens: 0, unreported: 0 },
      last_used: null,
      quota: null,
    };
  return {
    subscription: sub,
    day,
    month: { requests: 52, tokens: 136000, unreported: 2 },
    last_used: now - 500,
    quota: sub
      ? {
          source: "subscription",
          plan: "plus",
          checked_at: now,
          reset_credits: 2,
          windows: [
            {
              label: "codex",
              minutes: 300,
              used_percent: 34,
              resets_at: now + 4200,
            },
            {
              label: "codex",
              minutes: 10080,
              used_percent: 92,
              resets_at: now + 185400,
            },
          ],
        }
      : null,
  };
}
function assertAlias(alias) {
  assert.equal(alias.targets[0].alias, "openai");
  if (alias.strategy === "intent") {
    assert.equal(alias.routine_tiebreak, "gpt-5.4");
    assert.deepEqual(alias.decision, {
      connection: "decisions",
      model: "jev-latest",
    });
  } else if (alias.strategy === "canary") {
    assert.equal(alias.trial_percent, 5);
    assert.deepEqual(
      alias.targets.map((t) => t.model),
      ["gpt-5.4", id],
    );
  } else if (alias.strategy === "failover") {
    assert.deepEqual(
      alias.targets.map((t) => t.model),
      ["gpt-5.4", id],
    );
    assert.equal(alias.max_attempts, 2);
    assert.equal(alias.validate_output, true);
  } else {
    assert.equal(alias.strategy, "custom");
    assert.equal(alias.weights.cost, 25);
  }
}

function staticPath(s) {
  if (s === "/") return "index.html";
  if (s.startsWith("/_next/")) return s.slice(1);
  if (
    /^\/account\/(workspaces|profile|activity|budgets|caching|logs|providers|models)$/.test(
      s,
    )
  )
    return s.slice(1) + ".html";
  if (s === "/caching/defaults") return "caching/defaults.html";
  if (s === "/providers/connections") return "providers/connections.html";
  const profile =
    /^\/(account\/(?:providers|models)|providers|models\/catalog)\/[\w-]+$/.exec(
      s,
    );
  if (profile) return profile[1] + "/record.html";
  if (
    [
      "/overview",
      "/logs",
      "/budgets",
      "/jobs",
      "/providers",
      "/playground",
    ].includes(s)
  )
    return s.slice(1) + ".html";
  if (/^\/logs\/[^/]+$/.test(s)) return "logs/record.html";
  if (/^\/account\/logs\/[^/]+$/.test(s)) return "account/logs/record.html";
  const match =
    /^\/(providers\/connections|models|aliases|tokens|jobs|caching)(?:\/([\w-]+)(\/edit)?)?$/.exec(
      s,
    );
  if (!match) return null;
  const [, section, record, edit] = match;
  if (record === "add") return section + "/add.html";
  if (record) return section + "/record" + (edit ?? "") + ".html";
  return section + ".html";
}

function serveAsset(r, s, reject) {
  if (s === "/favicon.ico") return r.fulfill({ status: 204 });
  const rel = staticPath(s);
  if (!rel) return reject();
  const file = path.resolve(root, rel);
  if (!file.startsWith(root + path.sep) || !fs.existsSync(file))
    return reject();
  return r.fulfill({ path: file });
}

async function checkEditors(p, { width, go, snap, button }) {
  for (const [url, ready] of [
    ["aliases", "tbody a"],
    ["aliases/openai", ".facts"],
    ["aliases/openai/edit", "form"],
    ["aliases/add", "form"],
    ["tokens", "tbody a"],
    ["tokens/notebook", ".facts"],
    ["tokens/notebook/edit", "form"],
    ["tokens/add", "form"],
    ["models/add", "form"],
    ["models/" + key + "/edit", "form"],
  ]) {
    await go("/" + url);
    await snap(url.replaceAll("/", "-"), p.locator(ready));
    if (url === "aliases/openai/edit")
      await checkAliasEditor(p, { snap, width });
    if (url === "aliases/add") {
      assert.equal(await p.locator(".alias-policy .segment-count").count(), 0);
      assert(
        await button("Save alias").evaluate(
          (el) => el.getBoundingClientRect().bottom <= innerHeight,
        ),
      );
    }
    if (url === "models/add") {
      const model = p.locator('.ui-select[data-name="model"] > .combo-input');
      await model.waitFor();
      assert.equal(await model.evaluate((el) => el.checkValidity()), false);
      await model.click();
      await p.getByRole("option", { disabled: false }).first().waitFor();
      await p.keyboard.press("ArrowDown");
      await p.keyboard.press("Enter");
      assert.equal(
        await model.evaluate(
          (el) =>
            el.checkValidity() &&
            new FormData(el.form).get("model") === el.dataset.value,
        ),
        true,
      );
    }
  }
}

async function capture(browser, width, height) {
  const ctx = await browser.newContext({
    viewport: { width, height },
    locale: "en-US",
    timezoneId: "Asia/Kolkata",
    serviceWorkers: "block",
    reducedMotion: "reduce",
  });
  const p = await ctx.newPage(),
    errors = [],
    shots = [];
  const coverage = await require("./coverage.cjs")(p, "workspace-" + width);
  const folder = path.join(dest, String(width));
  fs.mkdirSync(folder, { recursive: true });
  await p.clock.setFixedTime(new Date(now * 1000));
  p.setDefaultTimeout(4500);
  let data = null;
  let jobsFailure = null;
  const jobs = [
    {
      id: "a".repeat(32),
      status: "succeeded",
      target: "studio",
      token_id: "notebook",
      token_name: "Notebook",
      created_at: now - 30,
      started_at: now - 25,
      finished_at: now - 5,
      as_of: now,
      start_by: now + 60,
      expires_at: now + 3600,
      error_code: null,
      http_status: 200,
      provider_hint: null,
      provider_status: null,
      restart_of: null,
      trace_id: "b".repeat(32),
      input_available: false,
    },
    {
      id: "c".repeat(32),
      status: "failed",
      target: "personal/m",
      token_id: "notebook",
      token_name: "Notebook",
      created_at: now - 60,
      started_at: now - 55,
      finished_at: now - 40,
      as_of: now,
      start_by: now + 60,
      expires_at: now + 3600,
      error_code: "provider_error",
      http_status: 502,
      provider_hint: null,
      provider_status: 503,
      restart_of: null,
      trace_id: null,
      input_available: true,
    },
  ];
  const connectionTests = [],
    catalogReads = [];
  const observe = monitoring.fixture(now);
  p.on("pageerror", (e) => errors.push(e.message));
  function sessionResponse(r, s) {
    if (s === "/api/account" || s === "/auth/accounts")
      return data
        ? r.fulfill({
            json: {
              csrf_token: data.csrf_token,
              active_account: "a".repeat(32),
              accounts: [
                {
                  id: "a".repeat(32),
                  name: "Example",
                  email: null,
                  expires: now + 3600,
                },
              ],
              name: null,
              email: null,
              workspaces: [
                {
                  id: data.owner,
                  name: "Default workspace",
                  description: "",
                  version: 1,
                  is_default: true,
                  created: now,
                  token_count: data.tokens.length,
                },
              ],
            },
          })
        : r.fulfill({ status: 401, json: { detail: "Sign in" } });
  }
  function testConnectionResponse(r, req, s) {
    if (s === "/api/workspace/connections/test") {
      assert.equal(req.method(), "POST");
      assert.equal(req.headers()["x-csrf-token"], "synthetic");
      const body = req.postDataJSON();
      connectionTests.push(body);
      if (body.settings?.api_key === "rejected")
        return r.fulfill({
          status: 502,
          json: {
            detail:
              "Provider returned HTTP 401. Check the credentials and model listing permissions.",
          },
        });
      return r.fulfill({
        json: { models: body.account === "east" ? 0 : 1, duration_ms: 36 },
      });
    }
  }
  function providerResponse(r, req, s, reject) {
    if (
      req.method() === "POST" &&
      s === "/api/workspace/providers/openai" &&
      data
    ) {
      if (req.postDataJSON().api_key !== "synthetic-only") return reject();
      assert(!Object.hasOwn(req.postDataJSON(), "base_url"));
      assert.deepEqual(req.postDataJSON().defaults, { web_search: true });
      assert.equal(req.postDataJSON().video_generation, true);
      assert.equal(req.postDataJSON().revision, data.revision);
      data = {
        ...data,
        providers: { openai: connection("openai") },
        revision: 2,
      };
      return r.fulfill({ json: { revision: 2 } });
    }
    if (req.method() === "PATCH" && s === "/api/workspace/connections/east") {
      assert.equal(req.postDataJSON().name, "east");
      assert(!Object.hasOwn(req.postDataJSON().settings, "base_url"));
      return r.fulfill({ json: { revision: ++data.revision } });
    }
    if (req.method() === "PATCH" && s === "/api/workspace/connections/lab") {
      assert.equal(req.postDataJSON().name, "lab");
      const url = req.postDataJSON().settings.base_url;
      assert.equal(url, "https://inference.lan:11434/v1");
      data.providers.lab.base_url = url;
      return r.fulfill({ json: { revision: ++data.revision } });
    }
    if (req.method() === "DELETE" && s === "/api/workspace/providers/east") {
      assert.equal(req.headers()["x-csrf-token"], "synthetic");
      return r.fulfill({ status: 409, json: { detail: "Still in use" } });
    }
    if (
      req.method() === "PUT" &&
      s === "/api/workspace/providers/personal/quota-budget"
    ) {
      const body = req.postDataJSON();
      assert.equal(body.revision, data.revision);
      data.quota_caps.personal = body.quota_caps;
      data.quota_tracking.personal = body.quota_tracking;
      return r.fulfill({ json: { revision: ++data.revision } });
    }
  }
  function aliasResponse(r, req, s) {
    if (
      s === "/api/workspace/aliases/studio/report" &&
      req.method() === "GET"
    ) {
      const metrics = {
        requests: 10,
        completed: 9,
        retries: 1,
        recovered: 1,
        timed_out: 1,
        cancelled: 0,
        checked: 9,
        invalid: 1,
        unchecked: 0,
        rated: 7,
        accepted: 6,
        p50_ms: 144,
        p95_ms: 630,
        p99_ms: 709,
        p95_router_ms: 20,
        decision_hits: 2,
        unknown_usage: 0,
        tokens: 810,
        cached_input_tokens: 180,
        reasoning_tokens: 60,
        classifier_tokens: 44,
        evaluator_tokens: 0,
        web_operations: 3,
        searches: 2,
        usage_estimate_usd: null,
        tokens_per_accepted: null,
        usd_per_accepted: null,
      };
      return r.fulfill({
        json: {
          policy_id: "c19ca9a0",
          days: 7,
          truncated: false,
          metrics,
          models: { [id]: metrics },
          versions: [
            {
              revision: 4,
              policy_id: "c19ca9a0",
              created: now,
              alias: data.aliases.studio,
            },
            {
              revision: 3,
              policy_id: "e31bd430",
              created: now - 60,
              alias: { strategy: "balanced", targets: [{ alias: "openai" }] },
            },
          ],
          recent: [
            {
              trace_id: "0123456789abcdef0123456789abcdef",
              created: now,
              policy_id: "c19ca9a0",
              outcome: "completed",
              model: id,
              effort: "high",
              latency_ms: 170,
              tokens: 81,
              attempts: 1,
              accepted: true,
            },
          ],
          recommendations: [],
        },
      });
    }
    if (
      s === "/api/workspace/aliases/studio/evaluate" &&
      req.method() === "POST"
    ) {
      assert.equal(req.headers()["x-csrf-token"], "synthetic");
      const payload = req.postDataJSON();
      assert.equal(payload.token_id, "notebook");
      assert.equal(payload.target, "studio");
      assert.equal(payload.execute, false);
      return r.fulfill({
        json: {
          executed: false,
          status: 200,
          accepted: true,
          elapsed_ms: 8,
          preflight: { valid: true, eligible_candidates: 2 },
        },
      });
    }
    if (s === "/api/workspace/aliases/studio" && data) {
      assert.equal(req.headers()["x-csrf-token"], "synthetic");
      if (req.method() === "DELETE") delete data.aliases.studio;
      else {
        const payload = req.postDataJSON();
        assertAlias(payload.alias);
        data.aliases.studio = payload.alias;
      }
      return r.fulfill({ json: { revision: ++data.revision } });
    }
  }
  function activityResponse(r, u, s) {
    if (
      (s === "/api/workspace/activity" ||
        s.startsWith("/api/workspace/logs")) &&
      data
    )
      return observe(r, u, data.tokens.length === 0);
    if (data && s === "/api/workspace/costs")
      return r.fulfill({
        json: {
          as_of: now,
          current: {
            calls: 0,
            metered: 0,
            known: "0",
            local: 0,
            subscription: 0,
            priced: 0,
            unresolved: 0,
          },
          groups: [],
          days: [],
        },
      });
    if (data && s === "/api/workspace/costs/budgets")
      return r.fulfill({
        json: {
          budgets: [],
          subjects: { workspace: { [data.owner]: "This workspace" } },
        },
      });
  }
  function jobResponse(r, u, s) {
    if (data && s === "/api/workspace/jobs") {
      if (jobsFailure)
        return r.fulfill({
          status: jobsFailure,
          json: { detail: "Jobs unavailable" },
        });
      const status = u.searchParams.get("status");
      const q = u.searchParams.get("q")?.toLowerCase();
      const items = jobs.filter(
        (job) =>
          (!status || (status !== "active" && job.status === status)) &&
          (!q || job.target.toLowerCase().includes(q) || job.id.includes(q)),
      );
      return r.fulfill({
        json: { counts: { succeeded: 1, failed: 1 }, items },
      });
    }
    if (data && s === "/api/workspace/jobs/" + jobs[0].id + "/result")
      return r.fulfill({
        json: {
          input_messages: [
            { role: "user", content: "Summarize release notes" },
          ],
          output: [
            {
              type: "message",
              content: [{ type: "output_text", text: "Ready for review." }],
            },
          ],
          requested_output: "text",
          model: "sample-model",
          web_search_calls: 0,
        },
      });
    if (data && s.startsWith("/api/workspace/jobs/")) {
      const job = jobs.find((item) => s.endsWith("/" + item.id));
      return job
        ? r.fulfill({ json: job })
        : r.fulfill({ status: 404, json: { detail: "Job not found" } });
    }
  }
  function catalogResponse(r, u, s) {
    if (s === "/api/workspace")
      return data
        ? r.fulfill({ json: data })
        : r.fulfill({ status: 401, json: { detail: "Sign in" } });
    if (s === "/api/account/catalog" && data)
      return r.fulfill({
        json: { revision: "sample", published: now, providers: [], models: [] },
      });
    if (s === "/api/workspace/catalog" && data)
      return r.fulfill({
        json: {
          revision: "sample",
          accounts: {},
          activity: {},
          local_models: [],
        },
      });
    if (s === "/api/workspace/playground/targets" && data)
      return r.fulfill({
        json: [
          { id: "studio", owned_by: "router", is_alias: true },
          { id: "personal/m", owned_by: "personal", is_alias: false },
        ],
      });
    if (s === "/api/workspace/models" && data) {
      const accounts = u.searchParams.getAll("account");
      catalogReads.push(accounts);
      return r.fulfill({
        json: models(data).filter(
          (c) => !accounts.length || accounts.includes(c.source.split("/")[1]),
        ),
      });
    }
    if (/^\/api\/workspace\/providers\/\w+\/usage$/.test(s) && data)
      return r.fulfill({ json: usage(s.includes("/personal/")) });
  }
  await ctx.route("**/*", (r) => {
    const req = r.request(),
      u = new URL(req.url()),
      s = u.pathname.startsWith(prefix + "/")
        ? u.pathname.slice(prefix.length)
        : u.pathname;
    const reject = () => {
      errors.push(req.method() + " " + s);
      return r.abort();
    };
    if (u.origin !== origin) return reject();
    if (s.startsWith("/api/workspace"))
      assert.equal(req.headers()["x-workspace-id"], empty.owner);
    const handled =
      sessionResponse(r, s) ??
      testConnectionResponse(r, req, s) ??
      providerResponse(r, req, s, reject) ??
      aliasResponse(r, req, s);
    if (handled) return handled;
    if (req.method() !== "GET") return reject();
    return (
      activityResponse(r, u, s) ??
      jobResponse(r, u, s) ??
      catalogResponse(r, u, s) ??
      serveAsset(r, s, reject)
    );
  });
  const go = (route) => p.goto(origin + (route === "/" ? "" : prefix) + route);
  const snap = async (name, ready) => {
    await coverage?.snapshot();
    await ready.first().waitFor({ state: "visible" });
    await p.evaluate(async () => {
      await document.fonts.ready;
      await Promise.all([...document.images].map((img) => img.decode()));
    });
    const route = new URL(p.url()).pathname.replace(prefix, "");
    if (route !== "/") await checkPageSpacing(p, name);
    await checkTables(p, name);
    if (route === "/overview") {
      assert.equal(
        await p.getByText(/^(Add connection|View connection)$/).count(),
        0,
      );
    }
    if (["/models", "/aliases", "/tokens"].includes(route)) {
      const add = p.locator('a[href="' + prefix + route + '/add"]');
      assert.equal(await add.count(), 1);
      assert(
        await add.evaluate((el) => {
          const tools = el.closest(".list-tools");
          return (
            tools &&
            Math.abs(
              el.getBoundingClientRect().right -
                tools.getBoundingClientRect().right,
            ) < 1
          );
        }),
        route,
      );
    }
    const metrics = await p.evaluate(() => {
      const grid = document.querySelector(".grid-scroll"),
        rows = [...document.querySelectorAll("tbody tr")];
      return {
        title: document.querySelector("h1")?.innerText,
        documentWidth: document.documentElement.scrollWidth,
        tableOverflow: grid ? grid.scrollWidth - grid.clientWidth : 0,
        rows: rows.map((el) => Math.round(el.getBoundingClientRect().height)),
        firstRowTop: rows.length
          ? Math.round(rows[0].getBoundingClientRect().top + scrollY)
          : null,
        sections: [...document.querySelectorAll("h2")].map(
          (el) => el.innerText,
        ),
      };
    });
    assert.equal(metrics.documentWidth, width, name);
    assert.equal(metrics.tableOverflow, 0, name);
    assert(!metrics.sections.includes("Record unavailable"), name);
    await p.screenshot({
      path: path.join(folder, name + ".png"),
      fullPage: true,
      animations: "disabled",
    });
    shots.push({ name, url: p.url().slice(origin.length), ...metrics });
  };
  const text = (value) => p.getByText(value, { exact: true });
  const link = (name) => p.getByRole("link", { name, exact: true });
  const button = (name) => p.getByRole("button", { name });
  await go("/");
  await snap("00-access", link("Sign in"));
  assert.equal(await p.title(), "AI Gateway");
  await text("Welcome to AI Gateway").waitFor();
  await text("AI Gateway").waitFor();
  data = { ...empty };
  await go("/overview");
  await snap("01-empty", text("Connect your first provider"));
  if (width <= 900) await button("Open menu").click();
  await link("Budgets").click();
  await snap("01-budgets", text("No budgets set."));
  if (width <= 900) await button("Open menu").click();
  await link("Provider accounts").click();
  await snap("02-add", link("Manage OpenAI accounts"));
  await link("Manage OpenAI accounts").click();
  await snap("03-method", link("Add account"));
  await link("Add account").click();
  await button(/^API key/).click();
  await snap("04-credentials", p.locator("input[name=key]"));
  const endpoint = p.locator('input[name="base_url"]');
  assert.equal(await endpoint.inputValue(), "https://api.openai.com/v1");
  assert.equal(await endpoint.isEditable(), false);
  const testConnection = button(/^Test connection$/);
  const secret = p.locator("input[name=key]");
  const providerFields = async () =>
    p
      .locator(".provider-editor")
      .evaluate((form) =>
        [...form.elements].map((el) => el.name).filter(Boolean),
      );
  await testConnection.click();
  assert.equal(connectionTests.length, 0);
  await secret.fill("rejected");
  await testConnection.click();
  const rejected = p
    .locator("[data-sonner-toast][data-type=error]")
    .filter({ hasText: /Provider returned HTTP 401/ });
  await rejected.waitFor();
  await secret.fill("synthetic-only");
  await rejected.waitFor({ state: "detached" });
  await testConnection.click();
  const passed = text("Connected · 1 model · 36 ms");
  await passed.waitFor();
  assert.deepEqual(connectionTests.at(-1), {
    settings: {
      provider_id: "openai",
      method: "api_key",
      api_key: "synthetic-only",
      concurrency: 8,
    },
  });
  assert.equal(data.revision, 1);
  await pickOption(
    p.locator(".ui-select[data-name=web_search] > .combo-input"),
    "allow",
  );
  assert(await p.getByLabel("Enable OpenAI-hosted video").isChecked());
  assert.equal(await passed.count(), 0);
  await button(/^Connect OpenAI/).click();
  await snap("05-connected", text("No recorded requests"));
  await link("View models").click();
  await snap("06-discovered", link(id));
  data = fixture();
  if (width === 1440 || width === 390) {
    await go("/budgets");
    const confirmation = async (message) => {
      const toast = p.locator("[data-sonner-toast]");
      await toast.getByText(message, { exact: true }).waitFor();
      await toast.getByRole("button", { name: "Dismiss notification" }).click();
      await toast.waitFor({ state: "detached" });
    };
    await button("New budget").click();
    await pickOption(p.getByLabel("Applies to"), "subscription");
    await p.getByRole("spinbutton", { name: /Weekly/ }).fill("90");
    await button("Create budget").click();
    await confirmation("Budget created.");
    await button(/Edit budget for OpenAI · personal.*Weekly/).click();
    await p.getByRole("spinbutton", { name: "Limit (%)" }).fill("95");
    await button("Save changes").click();
    await confirmation("Budget updated.");
    await button(/Delete budget for OpenAI · personal.*Weekly/).click();
    await p
      .getByRole("dialog")
      .getByRole("button", { name: "Delete budget" })
      .click();
    await confirmation("Budget deleted.");
    await text("No budgets set.").waitFor();
    assert.deepEqual(data.quota_tracking.personal, {});
    data = fixture();
  }
  await go("/overview");

  await snap("07-overview", text("Top API tokens"));
  const metricGroups = p.locator("dl.activity-metrics > .activity-metric");
  assert((await metricGroups.count()) > 0);
  for (const group of await metricGroups.all()) {
    assert.deepEqual(
      await group.evaluate((element) =>
        Array.from(element.children, (child) => child.tagName),
      ),
      ["DT", "DD", "DD"],
    );
  }
  const firstInterval = p.locator(".usage-chart .chart-interval").first();
  const visibleTime = (
    await firstInterval.locator("small").textContent()
  ).trim();
  assert(
    (await firstInterval.getAttribute("aria-label")).includes(visibleTime),
  );
  await pickOption(
    p.getByRole("combobox", { name: "Period", exact: true }),
    "7d",
  );
  await link("View logs").waitFor();
  const history = new URL(
    await link("View logs").getAttribute("href"),
    p.url(),
  );
  assert.equal(history.searchParams.get("period"), "7d");
  await go("/providers/connections?provider=openai");
  const supported = p.getByRole("table", { name: "supported models" });
  const accountRows = p
    .getByRole("table", { name: "provider accounts" })
    .locator("tbody tr");
  await snap("08-filter", supported);
  assert.equal(await accountRows.count(), 2);
  assert.equal(await link(id).count(), 2);
  assert.equal(await supported.getByText("Disabled").count(), 1);
  assert.deepEqual(catalogReads.at(-1), ["personal", "research"]);
  await go("/providers/connections");
  await snap("provider-directory", link("Manage Groq accounts"));
  const groq = link("Manage Groq accounts");
  await groq.getByText("Inference host").waitFor();
  assert(await groq.locator("img").evaluate((img) => img.naturalWidth > 0));
  await groq.click();
  await text("Inference for language and speech models.").waitFor();
  assert.equal(
    await link("Documentation").getAttribute("href"),
    "https://docs.example.org/models",
  );
  await snap("09-connections", supported);
  assert.deepEqual(catalogReads.at(-1), ["east", "west"]);
  assert(
    await p
      .locator("tbody .square:visible")
      .evaluateAll((items) =>
        items.every((x) => x.getBoundingClientRect().width >= 36),
      ),
  );
  if (width >= 1440) assert.deepEqual(shots.at(-1).rows.slice(0, 2), [48, 48]);
  const trigger = button("Disconnect east?");
  await trigger.click();
  const modal = p.getByRole("dialog");
  await modal.getByRole("button", { name: "Disconnect" }).click();
  await modal.getByText("Still in use").waitFor();
  assert.equal(
    await p
      .getByText("Provider account disconnected.", { exact: true })
      .count(),
    0,
  );
  await p.keyboard.press("Escape");
  await modal.waitFor({ state: "hidden" });
  assert(await trigger.evaluate((el) => el === document.activeElement));
  await go("/providers/connections?provider=openai");
  await link("personal").click();
  await supported.waitFor();
  await snap("10-detail", text("8%"));
  assert.deepEqual(catalogReads.at(-1), ["personal"]);
  await testConnection.click();
  await passed.waitFor();
  assert.deepEqual(connectionTests.at(-1), { account: "personal" });
  assert.equal(await p.locator("h1").innerText(), "personal");
  assert.equal(
    await link("View models").getAttribute("href"),
    prefix + "/models?provider=personal",
  );
  await p
    .getByRole("cell", { name: /136,000.*2 requests missing token counts/ })
    .waitFor();
  const usageTable = p.getByRole("table", {
    name: "Requests through this gateway",
  });
  assert.equal(await usageTable.locator("tbody tr").count(), 2);
  if (width >= 1440) {
    await usageTable.getByRole("button", { name: "Requests" }).click();
    assert.equal(await usageTable.locator("th[aria-sort]").count(), 1);
  }
  await button("Disconnect personal?").click();
  await modal.getByRole("button", { name: "Cancel" }).click();
  assert.deepEqual(
    await p
      .locator("progress")
      .evaluateAll((items) => items.map((x) => x.value)),
    [66, 8],
  );
  await link("Edit personal").click();
  await snap("11-reconnect", button("Continue with ChatGPT"));
  if (width <= 900) {
    const open = button("Open menu");
    await open.click();
    await p.keyboard.press("Escape");
    assert(await open.evaluate((el) => el === document.activeElement));
    await open.click();
  }
  await link("Models").click();
  await link("Workspace models").click();
  await snap("12-models", link(id));
  if (width >= 1440) {
    // Measure the outside of the shared border against the page gutter.
    const table = await p.locator(".grid-frame").boundingBox();
    const sidebar = await p.locator("aside").boundingBox();
    assert(
      table.x - sidebar.width <= 24 && width - table.x - table.width <= 24,
    );
    assert(shots.at(-1).firstRowTop <= 190);
  }
  const providerFilter = p.getByLabel("Filter by provider");
  const mobileSort = p.getByLabel("Sort results");
  assert.equal(await mobileSort.isVisible(), width <= 1050);
  if (width <= 1050) {
    const providers = p
      .getByRole("table", { name: "models", exact: true })
      .locator('tbody td[data-label="Provider account"]');
    const order = await providers.allTextContents();
    assert(order.length > 1);
    await pickOption(mobileSort, { label: "Provider account · Descending" });
    assert.deepEqual(
      await providers.allTextContents(),
      [...order].sort((a, b) => b.localeCompare(a, "en")),
    );
    await pickOption(mobileSort, { label: "Original order" });
    assert.deepEqual(await providers.allTextContents(), order);
  }
  if (width === 1440) {
    // Exercise the space lost to the sidebar on smaller desktop screens.
    for (const w of [1051, 1200, 1280, 1366, width]) {
      await p.setViewportSize({ width: w, height });
      const layout = await p.locator(".grid-scroll").evaluate((grid) => ({
        overflow: grid.scrollWidth - grid.clientWidth,
        splitBadge: [...grid.querySelectorAll(".pill")].some(
          (badge) => badge.getClientRects().length > 1,
        ),
      }));
      assert.deepEqual(
        layout,
        { overflow: 0, splitBadge: false },
        `models ${w}`,
      );
      assert.equal(await mobileSort.isVisible(), w < 1280);
    }
  }
  const box = await providerFilter.boundingBox();
  await providerFilter.click({
    position: { x: box.width - 20, y: box.height / 2 },
  });
  await p.getByRole("option", { name: "personal", exact: true }).click();
  assert.equal(await providerFilter.inputValue(), "personal");
  await providerFilter.click();
  await snap(
    "12-provider-picker",
    p.getByRole("option", { name: "All providers" }),
  );
  const optionSearch = p.getByRole("searchbox", { name: "Search options" });
  assert(await optionSearch.evaluate((el) => el === document.activeElement));
  await optionSearch.fill("nothing matches this name");
  await p.getByText("No matches", { exact: true }).waitFor();
  await p.keyboard.press("Escape");
  assert(await providerFilter.evaluate((el) => el === document.activeElement));
  assert.equal(await providerFilter.inputValue(), "personal");
  await p.locator('a[href="' + prefix + "/models/" + key + '"]').click();
  await snap("13-aliases", button("Copy direct model ID"));
  assert.equal(await p.locator("h1").innerText(), id);
  assert.equal(
    new URL(
      await link("Open Playground").getAttribute("href"),
      origin,
    ).searchParams.get("target"),
    "personal/" + id,
  );
  await text("personal/" + id).waitFor();
  await link("openai").waitFor();
  await p.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", {
      value: {
        writeText: async (value) => {
          window.copied = value;
        },
      },
    });
  });
  await button("Copy direct model ID").click();
  await text("Copied.").waitFor({ state: "attached" });
  assert.equal(await p.evaluate(() => window.copied), "personal/" + id);
  await p.getByText("410 ms", { exact: true }).waitFor();
  await text("Latency and token usage").click();
  await text("Rate limited").waitFor();
  await pickOption(p.getByLabel("Measurement window"), "5m");
  await p.getByText("No requests recorded in this window.").waitFor();
  await go(modelUrl("east", "openai/gpt-oss-120b"));
  await text("Request fee").waitFor();
  await text("Public rates · genai-prices").click();
  await text("≤ 5000 input tokens").first().waitFor();
  await text("≥ 5001 input tokens").first().waitFor();
  await snap("model-public-prices", text("Tier priority"));
  await go(modelUrl("lab", "tinyllama:latest"));
  await snap("model-local", text("lab/tinyllama:latest"));
  await text("No specifications reported for this model.").waitFor();
  assert.equal(await p.getByText("Referenced by").count(), 0);
  assert.equal(await link("Create image").count(), 0);
  await go(modelUrl("lab", longModel));
  await snap("model-long", text("lab/" + longModel));
  assert(
    await p
      .locator(".copy-line code")
      .evaluate((el) => el.scrollWidth <= el.clientWidth),
  );
  await p.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", { value: undefined });
  });
  await button("Copy direct model ID").click();
  await p.getByText(/Copy was blocked/).waitFor();
  assert.equal(
    await p.evaluate(() => window.getSelection().toString()),
    "lab/" + longModel,
  );
  await coverage?.snapshot();
  await go(modelUrl("research", id));
  await text("Disabled").first().waitFor();
  assert.equal(await link("Open Playground").count(), 0);
  await checkEditors(p, { width, go, snap, button });
  await go("/providers/connections?provider=ollama");
  await snap("provider-accounts-local", link("tinyllama:latest"));
  assert.deepEqual(catalogReads.at(-1), ["lab"]);
  assert.equal(await link("Add account").count(), 1);
  assert.equal(await link("Add without key").count(), 0);
  assert.equal(await link("Add API key").count(), 0);
  await link("Add account").click();
  await secret.waitFor();
  const newFields = await providerFields();
  assert.equal(await secret.getAttribute("required"), null);
  await endpoint.fill("https://inference.lan:11434/v1");
  await testConnection.click();
  await snap("provider-add-local", passed);
  assert.deepEqual(connectionTests.at(-1), {
    settings: {
      provider_id: "ollama",
      method: "keyless",
      base_url: "https://inference.lan:11434/v1",
      concurrency: 8,
    },
  });
  await endpoint.fill("https://secure.lan/v1");
  await secret.fill("draft-key");
  await testConnection.click();
  await passed.waitFor();
  assert.equal(connectionTests.at(-1).settings.method, "api_key");
  assert.equal(connectionTests.at(-1).settings.api_key, "draft-key");
  assert.equal(Object.keys(data.providers).length, 3);
  await go("/providers/connections/provider-east/edit");
  assert.equal(await endpoint.inputValue(), "https://api.groq.com/openai/v1");
  assert.equal(await endpoint.isEditable(), false);
  await testConnection.click();
  await text("Connected · No models returned · 36 ms").waitFor();
  assert.deepEqual(connectionTests.at(-1), {
    account: "east",
    settings: { provider_id: "groq", method: "api_key", concurrency: 8 },
  });
  await button("Save changes").click();
  await link("Edit east").waitFor();
  await go("/providers/connections/provider-lab/edit");
  const editName = p.getByLabel("Account name", { exact: true });
  await editName.fill("east");
  await text(
    "This account name is already in use in this workspace.",
  ).waitFor();
  assert(await editName.evaluate((field) => !field.checkValidity()));
  await editName.fill("lab");
  assert(await editName.evaluate((field) => field.checkValidity()));
  assert.equal(
    await endpoint.inputValue(),
    "https://inference.internal:11434/v1",
  );
  assert(await endpoint.isEditable());
  assert(newFields.includes("breaker"));
  assert.deepEqual(await providerFields(), newFields);
  await endpoint.fill("https://inference.lan:11434/v1");
  await testConnection.click();
  await snap("provider-edit-local", passed);
  assert.equal(connectionTests.at(-1).account, "lab");
  assert.equal(connectionTests.at(-1).settings.method, "keyless");
  await button("Save changes").click();
  await text("https://inference.lan:11434/v1").waitFor();
  await snap("provider-local", text("No recorded requests"));
  data.providers.lab.has_key = true;
  data.providers.lab.base_url = "https://secure.lan/v1";
  await go("/providers/connections/provider-lab/edit");
  await testConnection.click();
  await passed.waitFor();
  assert.equal(connectionTests.at(-1).settings.method, "api_key");
  assert(!Object.hasOwn(connectionTests.at(-1).settings, "api_key"));
  await endpoint.fill("https://new.lan/v1");
  assert(await secret.evaluate((el) => el.required));
  await p.getByLabel("Remove saved API key").check();
  await testConnection.click();
  await passed.waitFor();
  assert.equal(connectionTests.at(-1).settings.method, "keyless");
  await go("/providers/connections/add?provider=ollama&method=keyless");
  assert.equal(await endpoint.inputValue(), "");
  assert(await endpoint.isEditable());
  await go("/providers/connections/add?provider=vllm&method=api_key");
  assert.equal(await endpoint.inputValue(), "https://inference.internal/v1");
  assert(await endpoint.isEditable());
  await endpoint.fill("https://other.internal/v1");
  await go("/providers/connections/add");
  await p.getByRole("button", { name: /TypeSafe/ }).click();
  assert.equal(await endpoint.inputValue(), "https://api.typesafe.ai/v1");
  assert.equal(await endpoint.isEditable(), false);
  data = fixture();
  data.providers.decisions = connection("typesafe");
  await go("/models?provider=decisions");
  await p.getByText("Decision model", { exact: true }).first().waitFor();
  await link("jev-latest").first().click();
  await p.getByText("POST /v1/systemone").waitFor();
  assert.equal(await p.getByText("Web search", { exact: true }).count(), 0);
  await go("/aliases");
  await link("Add alias").click();
  await p.getByLabel("Alias name").fill("studio");
  await pickOption(p.getByLabel("Strategy"), "custom");
  await pickOption(
    p.getByRole("combobox", { name: "Target 1 account or alias" }),
    "alias:openai",
  );
  assert.equal(await p.getByLabel("decisions", { exact: true }).count(), 0);
  await snap("alias-add", button("Save alias"));
  await button("Save alias").click();
  await snap("alias-overview", button("Evaluate"));
  assert.deepEqual(
    await p
      .getByRole("navigation", { name: "Alias details" })
      .getByRole("button")
      .allTextContents(),
    ["Overview", "Evaluate", "Activity", "Versions"],
  );
  await go("/aliases/studio/edit");
  await button(/^Limits$/).click();
  await p.locator('input[name="min_context"]').fill("32000");
  await button("Save alias").click();
  await text("32000").waitFor();
  data.tokens[0].policy.connections = null;
  data.tokens[0].policy.models = null;
  await go("/aliases/studio/edit");
  await pickOption(p.getByLabel("Strategy"), "intent");
  await button("Save alias").click();
  await p.locator("#decision-account:focus").waitFor();
  await text("Choose an account to classify tasks.").waitFor();
  await pickOption(p.getByLabel("Decision provider account"), "decisions");
  await pickOption(p.getByLabel("Decision model"), "jev-latest");
  await pickOption(
    p.locator('.ui-select[data-name="routine_tiebreak"] > .combo-input'),
    "gpt-5.4",
  );
  await button("Save alias").click();
  await text("decisions/jev-latest").waitFor();
  await text("Routine tie preference").waitFor();
  await go("/aliases/studio/edit");
  await pickOption(p.getByLabel("Strategy"), "failover");
  await pickOption(
    p.getByRole("combobox", { name: "Primary model filter" }),
    "gpt-5.4",
  );
  await pickOption(
    p.getByRole("combobox", { name: "Fallback 1 account or alias" }),
    "alias:openai",
  );
  await pickOption(
    p.getByRole("combobox", { name: "Fallback 1 model filter" }),
    id,
  );
  await button(/^Responses$/).click();
  await p.getByLabel(/Check completion/).check();
  await pickOption(
    p.locator('.ui-select[data-name="attempts"] > .combo-input'),
    "2",
  );
  await button("Save alias").click();
  await button("Evaluate").click();
  await pickOption(
    p.getByRole("combobox", { name: "Evaluation token", exact: true }),
    "notebook",
  );
  await button("Check requests").click();
  await snap("alias-evaluate", text("Compatible"));
  const cases = p.getByLabel("Cases (JSON)");
  const sample = JSON.parse(await cases.inputValue());
  sample[0].request.max_total_tokens = 300;
  await cases.fill(JSON.stringify(sample));
  const baseline = p.getByLabel("Direct baseline (optional)");
  await baseline.click();
  assert.equal(await p.getByRole("option", { name: "studio" }).count(), 0);
  await p.getByRole("option", { name: "personal/m" }).click();
  await text(
    "Direct baselines cannot enforce per-request alias limits. Remove the baseline to keep these limits.",
  ).waitFor();
  assert.equal(await button("Check requests").isDisabled(), true);
  await pickOption(baseline, "");
  assert.equal(await button("Check requests").isDisabled(), false);
  await pickOption(
    p.getByRole("combobox", { name: "Mode", exact: true }),
    "live",
  );
  assert.equal(await button("Run comparison").isDisabled(), true);
  await button("Activity").click();
  await snap("alias-activity", text("Recent executions across versions"));
  await button("Versions").click();
  await snap("alias-versions", button("Restore revision 3?"));
  await button("Restore revision 3?").click();
  await p.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await go("/aliases/studio/edit");
  await pickOption(p.getByLabel("Strategy"), "canary");
  const traffic = p.getByLabel("Candidate traffic (%)");
  await traffic.fill("5");
  assert(
    await traffic.evaluate((el) => {
      const { x, y, width, height } = el.getBoundingClientRect();
      return document.elementFromPoint(x + width / 2, y + height / 2) === el;
    }),
    "Candidate percentage must stay visible while editing",
  );
  await snap("alias-rollout", button("Save alias"));
  await button("Save alias").click();
  await text("5%").waitFor();
  await go("/tokens/add");
  await p.getByLabel("Limit this token to selected aliases").check();
  assert.equal(await button("Create token").isDisabled(), true);
  await p.getByLabel("studio").check();
  await snap("token-aliases", button("Create token"));
  await go("/aliases");
  await snap("alias-list", link("studio"));
  await button("Delete alias studio?").click();
  await p
    .getByRole("dialog")
    .getByRole("button", { name: "Delete", exact: true })
    .click();
  await link("studio").waitFor({ state: "detached" });
  await link("openai").waitFor();
  data.aliases = { studio: {} };
  await go("/jobs");
  await snap("jobs", link("studio aaaaaaaa"));
  await link("personal/m cccccccc").waitFor();
  await text("Provider HTTP 503").waitFor();
  await link("personal/m cccccccc").click();
  await snap("job-failed", p.getByRole("heading", { name: "personal/m" }));
  await p.getByRole("alert").getByText("No response was saved.").waitFor();
  await p.getByRole("textbox", { name: "Job ID" }).waitFor();
  await button("Restart job").click();
  await p
    .getByRole("dialog")
    .getByText(/saved input and current routing rules/)
    .waitFor();
  await p.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await coverage?.snapshot();
  Object.assign(jobs[1], {
    status: "queued",
    started_at: null,
    finished_at: null,
    error_code: null,
    http_status: null,
    provider_status: null,
  });
  await go("/jobs/" + jobs[1].id);
  await text(/Waiting for capacity/).waitFor();
  await button("Cancel job").click();
  await p
    .getByRole("dialog")
    .getByText(/may still incur charges/)
    .waitFor();
  await p.getByRole("dialog").getByRole("button", { name: "Keep job" }).click();
  await coverage?.snapshot();
  Object.assign(jobs[1], {
    status: "failed",
    started_at: now - 55,
    finished_at: now - 40,
    error_code: "provider_error",
    http_status: 502,
    provider_status: 503,
  });
  await go("/jobs/" + jobs[0].id);
  await snap("job-result", p.getByRole("heading", { name: "Result" }));
  await text("Ready for review.").waitFor();
  await button("Erase result").click();
  await p
    .getByRole("dialog")
    .getByText(/permanently removes the saved response/)
    .waitFor();
  await p
    .getByRole("dialog")
    .getByRole("button", { name: "Keep result" })
    .click();
  await pickOption(p.getByRole("combobox", { name: "Result format" }), "json");
  await p.getByRole("textbox", { name: "Full response" }).waitFor();
  await coverage?.snapshot();
  await go("/jobs/" + "d".repeat(32));
  await text("Record unavailable").waitFor();
  await coverage?.snapshot();
  await go("/jobs");
  await link("studio aaaaaaaa").waitFor();
  await pickOption(p.getByRole("combobox", { name: "Job status" }), "active");
  await text("No jobs match these filters.").waitFor();
  await pickOption(p.getByRole("combobox", { name: "Job status" }), "");
  await p.getByRole("searchbox", { name: "Search jobs" }).fill("personal/m");
  await link("personal/m cccccccc").waitFor();
  await link("studio aaaaaaaa").waitFor({ state: "detached" });
  await coverage?.snapshot();
  jobsFailure = 403;
  await go("/jobs");
  await p.getByRole("alert").getByText("Jobs unavailable").waitFor();
  await coverage?.snapshot();
  jobsFailure = 500;
  await go("/jobs");
  await text("Jobs unavailable").waitFor();
  await coverage?.snapshot();
  jobsFailure = null;
  await monitoring.check(p, { go, link, button, text, snap, width });
  await coverage?.finish();
  await ctx.close();
  assert.deepEqual(errors, []);
  fs.writeFileSync(
    path.join(folder, "metrics.json"),
    JSON.stringify(shots, null, 2),
  );
  console.log(width, shots.length);
}
module.exports = {
  capture,
  serveAsset,
  sizes: [
    [1915, 938],
    [1440, 1024],
    [390, 844],
    [320, 844],
    [768, 844],
    [1024, 844],
  ],
};
