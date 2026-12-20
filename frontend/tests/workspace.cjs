// Run against the static Next export. All browser requests are answered in memory.
const monitoring = require("./monitoring.cjs");
const { chromium } = require("playwright");
const checkPageSpacing = require("./page-spacing.cjs");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const root = path.resolve(__dirname, "../out");
const dest = path.resolve(
  process.argv[2] || require("node:os").tmpdir() + "/ai-router-workspace",
);
const origin = "https://router.invalid";
const now = Date.parse("2026-12-18T10:30:00Z") / 1000;
const id = "gpt-6.3-astra";
const key = Buffer.from(JSON.stringify(["personal", id])).toString("base64url");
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
    base_url: p.base_url || "http://inference.internal:11434/v1",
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
  features: {},
  feature_defaults: {
    streaming: true,
    web_search: false,
    structured_output: true,
    reasoning_effort: true,
  },
  projects: {},
  native_projects: [],
  pins: {},
  routes: {},
  pools: {},
  pool_features: {},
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
    providers: {
      lab: connection("ollama"),
      east: connection("groq"),
      west: connection("groq"),
    },
    projects: { editorial: ["codex", "lab"] },
    pools: { openai: ["personal", "research"] },
    pool_features: { openai: { web_search: false } },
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
      models: {
        [n === "decisions"
          ? "jev-latest"
          : n === "lab"
            ? "qwen3:8b"
            : n === "openai"
              ? id
              : "openai/gpt-oss-120b"]: "listed",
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
  const folder = path.join(dest, String(width));
  fs.mkdirSync(folder, { recursive: true });
  await p.clock.setFixedTime(new Date(now * 1000));
  p.setDefaultTimeout(4500);
  let data = null;
  const observe = monitoring.fixture(now);
  p.on("pageerror", (e) => errors.push(e.message));
  await ctx.route("**/*", async (r) => {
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
    if (s.startsWith("/api/workspace"))
      assert.equal(req.headers()["x-workspace-id"], empty.owner);
    if (
      req.method() === "POST" &&
      s === "/api/workspace/providers/openai" &&
      data
    ) {
      if (req.postDataJSON().api_key !== "synthetic-only") return reject();
      assert(!Object.hasOwn(req.postDataJSON(), "base_url"));
      data = {
        ...data,
        providers: { openai: connection("openai") },
        revision: 2,
      };
      return r.fulfill({ json: { revision: 2 } });
    }
    if (req.method() === "PUT" && s === "/api/workspace/providers/east") {
      assert(!Object.hasOwn(req.postDataJSON(), "base_url"));
      return r.fulfill({ json: { revision: ++data.revision } });
    }
    if (req.method() === "PUT" && s === "/api/workspace/providers/lab") {
      const url = req.postDataJSON().base_url;
      assert.equal(url, "http://inference.lan:11434/v1");
      data.providers.lab.base_url = url;
      return r.fulfill({ json: { revision: ++data.revision } });
    }
    if (req.method() === "DELETE" && s === "/api/workspace/providers/east") {
      assert.equal(req.headers()["x-csrf-token"], "synthetic");
      return r.fulfill({ status: 409, json: { detail: "Still in use" } });
    }
    if (s === "/api/workspace/routes/studio/report" && req.method() === "GET") {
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
              route: data.routes.studio,
            },
            {
              revision: 3,
              policy_id: "e31bd430",
              created: now - 60,
              route: { strategy: "balanced", pools: ["openai"] },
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
      s === "/api/workspace/routes/studio/evaluate" &&
      req.method() === "POST"
    ) {
      assert.equal(req.headers()["x-csrf-token"], "synthetic");
      const payload = req.postDataJSON();
      assert.equal(payload.token_id, "notebook");
      assert.equal(payload.target, "route/studio");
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
    if (
      s === "/api/workspace/routes/studio/simulate" &&
      req.method() === "POST"
    ) {
      assert.equal(req.headers()["x-csrf-token"], "synthetic");
      if (data.routes.studio.strategy === "intent") {
        if (req.postDataJSON().routing_task) {
          assert.equal(
            req.postDataJSON().routing_task,
            "Extract product fields",
          );
          assert.equal(req.postDataJSON().prompt, null);
          assert.equal(req.postDataJSON().reasoning_effort, "none");
          return r.fulfill({
            json: [
              {
                model: id,
                connection: "personal",
                target: "pool/openai",
                status: "excluded",
                reason: "Unsupported reasoning effort",
              },
            ],
          });
        }
        assert.equal(req.postDataJSON().prompt, "write an email for me");
        assert.equal(req.postDataJSON().token_id, "notebook");
        return r.fulfill({
          json: [
            {
              model: id,
              connection: "personal",
              target: "pool/openai",
              status: "selected",
              score: 45,
              metrics: { cost: 0, quality: 64 },
              subscription: true,
              assessment: {
                model: "jev-v1",
                task: "routine",
                confidence: 0.5,
                explanation:
                  "Routine led by 40 percentage points, clearing the 20-point threshold.",
                probabilities: {
                  routine: 0.5,
                  reasoning: 0.1,
                  research: 0.09,
                  extraction: 0.06,
                },
                weights: {
                  cost: 45,
                  quality: 0,
                  latency: 30,
                  reliability: 10,
                  throughput: 15,
                },
              },
            },
          ],
        });
      }
      assert.equal(req.postDataJSON().input_tokens, 512);
      if (req.postDataJSON().unavailable_models?.length) {
        assert.deepEqual(req.postDataJSON().unavailable_models, [id]);
        return r.fulfill({
          json: [
            {
              model: id,
              connection: "personal",
              target: "pool/openai",
              status: "excluded",
              reason: "Simulated unavailable",
            },
          ],
        });
      }
      return r.fulfill({
        json: [
          {
            model: id,
            connection: "personal",
            target: "pool/openai",
            score: 95,
            subscription: true,
            status: "selected",
            reason: "Meets limits",
          },
          {
            model: id,
            connection: "research",
            target: "pool/openai",
            status: "excluded",
            reason: "Model disabled",
          },
        ],
      });
    }
    if (s === "/api/workspace/routes/studio" && data) {
      assert.equal(req.headers()["x-csrf-token"], "synthetic");
      if (req.method() === "DELETE") delete data.routes.studio;
      else {
        const payload = req.postDataJSON();
        assert.deepEqual(payload.route.pools, ["openai"]);
        if (payload.route.strategy === "intent") {
          assert.equal(payload.route.routine_tiebreak, "gpt-5.4");
          assert.deepEqual(payload.route.decision, {
            connection: "decisions",
            model: "jev-latest",
          });
        } else if (payload.route.strategy === "canary") {
          assert.equal(payload.route.trial_percent, 5);
          assert.deepEqual(payload.route.models, ["gpt-5.4", id]);
        } else if (payload.route.strategy === "ordered") {
          assert.deepEqual(payload.route.models, ["gpt-5.4", id]);
          assert.equal(payload.route.max_attempts, 2);
          assert.equal(payload.route.validate_output, true);
        } else {
          assert.equal(payload.route.strategy, "custom");
          assert.equal(payload.route.weights.cost, 25);
        }
        data.routes = { studio: payload.route };
      }
      return r.fulfill({ json: { revision: ++data.revision } });
    }
    if (req.method() !== "GET") return reject();
    if (
      (s === "/api/workspace/activity" ||
        s.startsWith("/api/workspace/logs")) &&
      data
    )
      return observe(r, u, data.tokens.length === 0);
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
        json: { revision: "sample", accounts: {}, activity: {} },
      });
    if (s === "/api/workspace/models" && data)
      return r.fulfill({ json: models(data) });
    if (/^\/api\/workspace\/providers\/\w+\/usage$/.test(s) && data)
      return r.fulfill({ json: usage(s.includes("/personal/")) });
    if (s === "/favicon.ico") return r.fulfill({ status: 204 });
    let rel = s === "/" ? "index.html" : s.slice(1);
    if (!s.startsWith("/_next/")) {
      if (["/overview", "/logs"].includes(s)) rel = s.slice(1) + ".html";
      else if (/^\/logs\/[a-f0-9]{32}$/.test(s)) rel = "logs/record.html";
      else if (s !== "/") {
        const match = s.match(
          /^\/(providers\/connections|models|pools|routes|tokens)(?:\/([\w-]+)(\/edit)?)?$/,
        );
        if (!match) return reject();
        rel =
          match[1] +
          (match[2]
            ? match[2] === "add"
              ? "/add"
              : "/record" + (match[3] ?? "")
            : "") +
          ".html";
      }
    }
    const file = path.resolve(root, rel);
    if (!file.startsWith(root + path.sep) || !fs.existsSync(file))
      return reject();
    return r.fulfill({ path: file });
  });
  const go = (route) => p.goto(origin + (route === "/" ? "" : prefix) + route);
  const snap = async (name, ready) => {
    await ready.first().waitFor({ state: "visible" });
    await p.evaluate(async () => {
      await document.fonts.ready;
      await Promise.all([...document.images].map((img) => img.decode()));
    });
    const route = new URL(p.url()).pathname.replace(prefix, "");
    if (route !== "/") await checkPageSpacing(p, name);
    if (route === "/overview") {
      assert.equal(
        await p.getByText(/^(Add connection|View connection)$/).count(),
        0,
      );
    }
    if (["/models", "/pools", "/tokens"].includes(route)) {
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
  data = { ...empty };
  await go("/overview");
  await snap("01-empty", text("Connect your first provider"));
  if (width <= 900) await button("Open menu").click();
  await link("Provider accounts").click();
  await snap("02-add", link("Manage OpenAI accounts"));
  await link("Manage OpenAI accounts").click();
  await snap("03-method", link("Add with OAuth"));
  await link("Add API key").click();
  await snap("04-credentials", p.locator("input[name=key]"));
  const endpoint = p.locator('input[name="base_url"]');
  assert.equal(await endpoint.inputValue(), "https://api.openai.com/v1");
  assert.equal(await endpoint.isEditable(), false);
  await p.locator("input[name=key]").fill("synthetic-only");
  await button(/^Connect OpenAI/).click();
  await snap("05-connected", text("No recorded requests"));
  await link("View models").click();
  await snap("06-discovered", link(id));
  data = fixture();
  await go("/overview");

  await snap("07-overview", text("Top API tokens"));
  await p
    .getByRole("combobox", { name: "Period", exact: true })
    .selectOption("7d");
  await link("View logs").waitFor();
  const history = new URL(
    await link("View logs").getAttribute("href"),
    p.url(),
  );
  assert.equal(history.searchParams.get("period"), "7d");
  await go("/providers/connections?provider=openai");
  await snap("08-filter", link("personal"));
  assert.equal(await p.locator("tbody tr").count(), 2);
  await go("/providers/connections");
  await snap("provider-directory", link("Manage Groq accounts"));
  await link("Manage Groq accounts").click();
  await snap("09-connections", link("east"));
  assert(
    await p
      .locator("tbody .square:visible")
      .evaluateAll((items) =>
        items.every((x) => x.getBoundingClientRect().width >= 36),
      ),
  );
  if (width >= 1440) assert.deepEqual(shots.at(-1).rows, [48, 48]);
  const trigger = button("Disconnect east?");
  await trigger.click();
  const modal = p.getByRole("dialog");
  await modal.getByRole("button", { name: "Disconnect" }).click();
  await modal.getByText("Still in use").waitFor();
  await p.keyboard.press("Escape");
  await modal.waitFor({ state: "hidden" });
  assert(await trigger.evaluate((el) => el === document.activeElement));
  await go("/providers/connections?provider=openai");
  await link("personal").click();
  await snap("10-detail", text("8%"));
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
    const table = await p.locator(".grid-scroll").boundingBox();
    const sidebar = await p.locator("aside").boundingBox();
    assert(
      table.x - sidebar.width <= 24 && width - table.x - table.width <= 24,
    );
    assert(shots.at(-1).firstRowTop <= 190);
  }
  const providerFilter = p.getByLabel("Filter by provider");
  assert.equal(await p.getByLabel("Sort results").isVisible(), width <= 1050);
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
      assert.equal(await p.getByLabel("Sort results").isVisible(), w < 1280);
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
  await p.keyboard.press("Escape");
  assert.equal(await providerFilter.inputValue(), "personal");
  await p.locator('a[href="' + prefix + "/models/" + key + '"]').click();
  await snap("13-routes", p.locator("input[readonly]").last());
  await p.getByText("410 ms", { exact: true }).waitFor();
  await p.getByLabel("Measurement window").selectOption("5m");
  await p.getByText("No requests recorded in this window.").waitFor();
  assert.equal(
    await p.locator("input[readonly]").last().inputValue(),
    "pool/openai/" + id,
  );
  for (const [url, ready] of [
    ["pools", "tbody a"],
    ["pools/openai", ".facts"],
    ["pools/openai/edit", "form"],
    ["pools/add", "form"],
    ["tokens", "tbody a"],
    ["tokens/notebook", ".facts"],
    ["tokens/notebook/edit", "form"],
    ["tokens/add", "form"],
    ["models/add", "form"],
    ["models/" + key + "/edit", "form"],
  ]) {
    await go("/" + url);
    await snap(url.replaceAll("/", "-"), p.locator(ready));
    if (url === "models/add") {
      const model = p.locator('select[name="model"]');
      await model
        .locator("option:not([disabled])")
        .first()
        .waitFor({ state: "attached" });
      assert.equal(
        await model.evaluate((el) => el.validity.valueMissing),
        true,
      );
      await model.click();
      await p.keyboard.press("ArrowDown");
      await p.keyboard.press("Enter");
      assert.equal(
        await model.evaluate(
          (el) =>
            el.checkValidity() &&
            new FormData(el.form).get("model") === el.value,
        ),
        true,
      );
    }
  }
  await go("/providers/connections/provider-east/edit");
  assert.equal(await endpoint.inputValue(), "https://api.groq.com/openai/v1");
  assert.equal(await endpoint.isEditable(), false);
  await button("Save changes").click();
  await link("Edit east").waitFor();
  await go("/providers/connections/provider-lab/edit");
  assert.equal(
    await endpoint.inputValue(),
    "http://inference.internal:11434/v1",
  );
  assert(await endpoint.isEditable());
  await endpoint.fill("http://inference.lan:11434/v1");
  await button("Save changes").click();
  await text("http://inference.lan:11434/v1").waitFor();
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
  await go("/routes");
  await link("Add route").click();
  await p.getByLabel("Route name").fill("studio");
  await p.getByLabel("Strategy").selectOption("custom");
  await p.getByLabel("pool/openai").check();
  assert.equal(await p.getByLabel("decisions", { exact: true }).count(), 0);
  await snap("route-add", button("Save route"));
  await button("Save route").click();
  await p.getByLabel("Estimated input tokens").fill("512");
  await button("Simulate").click();
  await snap("route-simulation", text("Selected personal / " + id));
  await button("Simulate without " + id).click();
  await text("No eligible model").waitFor();
  await button("Restore all models").click();
  await text("Selected personal / " + id).waitFor();
  await go("/routes/studio/edit");
  await text("Candidate filters").click();
  await p.locator('input[name="min_context"]').fill("32000");
  await button("Save route").click();
  await text("32000").waitFor();
  data.tokens[0].policy.connections = null;
  data.tokens[0].policy.models = null;
  await go("/routes/studio/edit");
  await p.getByLabel("Strategy").selectOption("intent");
  assert.equal(await button("Save route").isDisabled(), true);
  await p.getByLabel("Decision provider account").selectOption("decisions");
  await p.getByLabel("Decision model").selectOption("jev-latest");
  await p.locator('select[name="routine_tiebreak"]').selectOption("gpt-5.4");
  await button("Save route").click();
  await p.locator('select[name="token"]').selectOption("notebook");
  await p.getByLabel("Test prompt").fill("write an email for me");
  await button("Run decision").click();
  await snap("intent-result", text("jev-v1"));
  await p.getByText(/Routine led by 40/).waitFor();
  await p.getByLabel("Routing task (optional)").fill("Extract product fields");
  assert.equal(await p.getByLabel("Test prompt").isDisabled(), true);
  await p.locator('select[name="effort"]').selectOption("none");
  await button("Run decision").click();
  await p.getByText(/Choose Model default/).waitFor();
  await go("/routes/studio/edit");
  await p.getByLabel("Strategy").selectOption("ordered");
  await p.getByLabel("Add model in priority order").selectOption("gpt-5.4");
  await p.getByLabel("Add model in priority order").selectOption(id);
  await text("Answer validation").click();
  await p.getByLabel(/Check completion/).check();
  await p.locator('select[name="attempts"]').selectOption("2");
  await button("Save route").click();
  await button("Simulate").waitFor();
  await button("Evaluate").click();
  await p.getByLabel("Evaluation token").selectOption("notebook");
  await button("Check requests").click();
  await snap("route-evaluate", text("Compatible"));
  const cases = p.getByLabel("Cases (JSON)");
  const sample = JSON.parse(await cases.inputValue());
  sample[0].request.max_total_tokens = 300;
  await cases.fill(JSON.stringify(sample));
  const baseline = p.getByLabel("Direct baseline (optional)");
  await baseline.fill("pool/team/m");
  await text(
    "Direct baselines cannot enforce per-request route limits. Remove the baseline to keep these limits.",
  ).waitFor();
  assert.equal(await button("Check requests").isDisabled(), true);
  await baseline.fill("");
  assert.equal(await button("Check requests").isDisabled(), false);
  await p
    .getByRole("combobox", { name: "Mode", exact: true })
    .selectOption("live");
  assert.equal(await button("Run comparison").isDisabled(), true);
  await button("Activity").click();
  await snap("route-activity", text("Recent executions across versions"));
  await button("Versions").click();
  await snap("route-versions", button("Restore revision 3?"));
  await button("Restore revision 3?").click();
  await p.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await go("/routes/studio/edit");
  await p.getByLabel("Strategy").selectOption("canary");
  const traffic = p.getByLabel("Candidate traffic (%)");
  await traffic.fill("5");
  assert(
    await traffic.evaluate((el) => {
      const { x, y, width, height } = el.getBoundingClientRect();
      return document.elementFromPoint(x + width / 2, y + height / 2) === el;
    }),
    "Candidate percentage must stay visible while editing",
  );
  await snap("route-rollout", button("Save route"));
  await button("Save route").click();
  await p.getByLabel(/Simulate the candidate/).check();
  await go("/tokens/add");
  await p.getByLabel("Limit this token to selected routes").check();
  assert.equal(await button("Create token").isDisabled(), true);
  await p.getByLabel("route/studio").check();
  await snap("token-routes", button("Create token"));
  await go("/routes");
  await snap("route-list", link("studio"));
  await button("Delete route studio?").click();
  await p
    .getByRole("dialog")
    .getByRole("button", { name: "Delete", exact: true })
    .click();
  await p.getByText(/No routes yet/).waitFor();
  data.routes = { studio: {} };
  await monitoring.check(p, { go, link, button, text, snap, width });
  await ctx.close();
  assert.deepEqual(errors, []);
  fs.writeFileSync(
    path.join(folder, "metrics.json"),
    JSON.stringify(shots, null, 2),
  );
  console.log(width, shots.length);
}
(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    for (const width of [1915, 1440, 390, 320, 768, 1024])
      await capture(
        browser,
        width,
        width === 1915 ? 938 : width === 1440 ? 1024 : 844,
      );
  } finally {
    await browser.close();
  }
})();
