// Run against the static Next export. All browser requests are answered in memory.
const { chromium } = require("playwright");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const root = path.resolve(__dirname, "../../../frontend/out");
const dest = path.resolve(process.argv[2] || "p1-captures");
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
  ["groq", "Groq", ["api_key"], "https://api.groq.com/openai/v1"],
  ["ollama", "Ollama", ["keyless", "api_key"], null, true],
  ["vllm", "vLLM", ["keyless", "api_key"], null, true],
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
  pools: {},
  pool_features: {},
  codex: false,
  rules: {},
  disabled: {},
  tokens: [],
};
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
      models: {
        [id]: n === "research" ? "disabled" : "default",
        "gpt-5.4": "listed",
      },
    })),
    ...Object.keys(data.providers).map((n) => ({
      source: "provider/" + n,
      models: {
        [n === "lab"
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
  p.on("pageerror", (e) => errors.push(e.message));
  await ctx.route("**/*", async (r) => {
    const req = r.request(),
      u = new URL(req.url()),
      s = u.pathname;
    const reject = () => {
      errors.push(req.method() + " " + s);
      return r.abort();
    };
    if (u.origin !== origin) return reject();
    if (
      req.method() === "POST" &&
      s === "/api/workspace/providers/openai" &&
      data
    ) {
      if (req.postDataJSON().api_key !== "synthetic-only") return reject();
      data = {
        ...data,
        providers: { openai: connection("openai") },
        revision: 2,
      };
      return r.fulfill({ json: { revision: 2 } });
    }
    if (req.method() !== "GET") return reject();
    if (s === "/api/workspace")
      return data
        ? r.fulfill({ json: data })
        : r.fulfill({ status: 401, json: { detail: "Sign in" } });
    if (s === "/api/workspace/models" && data)
      return r.fulfill({ json: models(data) });
    if (/^\/api\/workspace\/providers\/\w+\/usage$/.test(s) && data)
      return r.fulfill({ json: usage(s.includes("/personal/")) });
    if (s === "/favicon.ico") return r.fulfill({ status: 204 });
    let rel = s === "/" ? "index.html" : s.slice(1);
    if (!s.startsWith("/_next/")) {
      if (
        s !== "/" &&
        !/^\/(providers|models|pools|tokens)(\/[\w-]+(\/edit)?)?$/.test(s)
      )
        return reject();
      if (s !== "/")
        rel = rel.replace(/^([^/]+)\/(?!add$)[^/]+/, "$1/record") + ".html";
    }
    const file = path.resolve(root, rel);
    if (!file.startsWith(root + path.sep) || !fs.existsSync(file))
      return reject();
    return r.fulfill({ path: file });
  });
  const go = (route) => p.goto(origin + route);
  const snap = async (name, ready) => {
    await ready.first().waitFor({ state: "visible" });
    await p.evaluate(async () => {
      await document.fonts.ready;
      await Promise.all([...document.images].map((img) => img.decode()));
    });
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
  await go("/providers");
  await snap("01-empty", link("Add provider"));
  await link("Add provider").click();
  await snap("02-add", text("Choose a provider"));
  await button(/^OpenAI/).click();
  await snap("03-method", text("How would you like to connect?"));
  await button(/^API key/).click();
  await snap("04-credentials", p.locator("input[name=key]"));
  await p.locator("input[name=key]").fill("synthetic-only");
  await button(/^Connect OpenAI/).click();
  await snap("05-connected", text("No recorded requests"));
  await link("View models").click();
  await snap("06-discovered", link(id));
  data = fixture();
  await go("/providers");
  await snap("07-connections", link("personal"));
  await link("Models").click();
  await snap("08-models", link(id));
  await p.getByLabel("Filter by provider").selectOption("personal");
  await snap("09-filtered", p.locator('a[href="/models/' + key + '"]'));
  await link(id).click();
  await snap("10-routes", text("pool/openai/" + id));
  await link("Pools").click();
  await link("openai").click();
  await snap("11-pool-check", text("pool/openai"));
  for (const [tag, route, selector] of [
    ["12-usage", "providers/codex-personal", ".usage-card"],
    ["13-edit-connection", "providers/codex-personal/edit", "form"],
    ["14-pools", "pools", "tbody a"],
    ["15-create-pool", "pools/add", "form"],
    ["16-pool", "pools/openai", ".facts"],
    ["17-edit-pool", "pools/openai/edit", "form"],
    ["18-create-rule", "models/add", "form"],
    ["19-edit-rule", "models/" + key + "/edit", "form"],
    ["20-tokens", "tokens", "tbody a"],
    ["21-create-token", "tokens/add", "form"],
    ["22-token", "tokens/notebook", ".facts"],
    ["23-edit-token", "tokens/notebook/edit", "form"],
  ]) {
    await go("/" + route);
    if (tag === "23-edit-token") await text("gpt-5.4").first().waitFor();
    if (tag === "18-create-rule")
      await p
        .locator('option:has-text("qwen3:8b")')
        .waitFor({ state: "attached" });
    await snap(tag, p.locator(selector));
  }
  await go("/pools/openai");
  await button("Delete pool openai?").click();
  await snap("24-confirm", p.getByRole("dialog"));
  await ctx.close();
  assert.deepEqual(errors, []);
  assert.equal(shots.length, 25);
  assert.equal(
    new Set(
      shots
        .filter((x) => x.url !== "/")
        .map((x) =>
          x.url
            .split("?")[0]
            .replace(
              /^\/(providers|models|tokens|pools)\/(?!add$)[^/]+/,
              "/$1/[id]",
            ),
        ),
    ).size,
    16,
  );
  fs.writeFileSync(
    path.join(folder, "metrics.json"),
    JSON.stringify(shots, null, 2) + "\n",
  );
  console.log(width, shots.length);
}
(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    for (const [w, h] of [
      [1440, 1024],
      [390, 844],
    ])
      await capture(browser, w, h);
  } finally {
    await browser.close();
  }
})();
