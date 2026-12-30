const { test, expect } = require("@playwright/test");

test("agents can discover the docs and the token API from the site root", async ({
  request,
}) => {
  const robots = await request.get("/robots.txt");
  expect(robots.headers()["content-type"]).toContain("text/plain");
  expect(await robots.text()).toMatch(
    /^Sitemap: https?:\/\/.*\/ai-gateway\/sitemap.xml$/m,
  );
  const catalog = await (
    await request.get("/.well-known/ai-catalog.json")
  ).json();
  const api = catalog.entries.find(
    (entry) => entry.type === "application/vnd.oai.openapi+json",
  );
  expect(new URL(api.url).pathname).toBe("/ai-gateway/inference.openapi.json");
  const spec = await (await request.get(new URL(api.url).pathname)).json();
  expect(Object.keys(spec.paths)).toContain("/v1/chat/completions");
  expect(Object.keys(spec.paths).every((path) => path.startsWith("/v1/"))).toBe(
    true,
  );
  const index = await (await request.get("/llms.txt")).text();
  expect(index).toBe(await (await request.get("./llms.txt")).text());
  expect(index).toMatch(/^# AI Gateway\n\n> /);
  expect(index).toContain(api.url);
});

test("the Markdown index covers every sitemap page and preserves examples", async ({
  request,
}) => {
  const sitemap = await (await request.get("./sitemap.xml")).text();
  const index = await (await request.get("./llms.txt")).text();
  const links = Array.from(
    index.matchAll(/\]\((https?:[^)]+\/index\.md)\)/g),
    (match) => match[1],
  );
  const pages = Array.from(sitemap.matchAll(/<loc>([^<]+)<\/loc>/g), (match) =>
    match[1].replace(/\/?$/, "/index.md"),
  );
  const paths = pages.map((link) => new URL(link).pathname);
  expect(paths).toContain("/ai-gateway/providers/anthropic/index.md");
  expect(paths).toContain("/ai-gateway/index.md");
  expect(links.toSorted()).toEqual(pages.toSorted());
  const full = await (await request.get("./llms-full.txt")).text();
  for (const link of links) {
    const response = await request.get(new URL(link).pathname);
    expect(response.headers()["content-type"], link).toContain("text/markdown");
    const text = await response.text();
    expect(text, link).toMatch(/^# .+/);
    expect(text, link).not.toMatch(
      /import .*@site|<Operation |Skip to main content|Try itcURL|data:image/,
    );
    expect(full.includes(text.trim()), link).toBe(true);
  }
  expect(full).toContain("docker compose up");
  expect(full).toContain("![Organization name set to Acme Studio");
  expect(full).toContain("Bearer <gateway-token>");
  expect(full).toMatch(/curl --request GET \\\n +--url '/);
});

test("HTML links to a readable Markdown alternative without client scripting", async ({
  request,
}) => {
  const url = "./api-reference/models/list-models/";
  const html = await (await request.get(url)).text();
  expect(html).toContain('rel="ai-catalog"');
  expect(html).toContain(
    'href="/ai-gateway/api-reference/models/list-models/index.md"',
  );
  const md = await (await request.get(url + "index.md")).text();
  expect(md).toContain("# List models");
  expect(md).toContain("GET");
  expect(md).toContain("401");
  expect(md).toContain("is_alias");
});

test("agents can identify operations, nested fields and errors without opening controls", async ({
  request,
}) => {
  const index = await (await request.get("./llms.txt")).text();
  expect(index).toContain("GET /v1/models");
  const models = await (
    await request.get("./api-reference/models/list-models/index.md")
  ).text();
  expect(models).toContain("data[].is_alias");
  expect(models).toContain("Invalid or missing API token.");
  const chat = await (
    await request.get("./api-reference/chat/create-chat-completion/index.md")
  ).text();
  expect(chat).toContain("choices[].message.content");
  expect(chat).toContain("messages[].role");
});

test("production preview distinguishes assets, missing resources and discovery files", async ({
  request,
}) => {
  const page = await request.get("./");
  const css = /href="([^"]+\.css)"/.exec(await page.text())[1];
  const assets = await request.get(css, {
    headers: { "accept-encoding": "gzip" },
  });
  expect(assets.headers()["content-encoding"]).toBe("gzip");
  expect(assets.headers()["cache-control"]).toContain("immutable");
  expect(page.headers()["cache-control"]).not.toContain("immutable");
  expect(
    (await request.get("/llms-full.txt")).headers()["content-type"],
  ).toContain("text/plain");
  expect((await request.get("./does-not-exist/index.md")).status()).toBe(404);
  expect((await request.get("/")).url()).toMatch(/\/ai-gateway\/$/);
});

test("root discovery files stay available from the preview startup snapshot", async ({
  request,
}, info) => {
  const fs = require("node:fs");
  const { once } = require("node:events");
  const createPreview = require("../scripts/preview.cjs");
  const root = info.outputPath("build");
  fs.mkdirSync(root);
  const files = ["robots.txt", "llms.txt", "llms-full.txt", "ai-catalog.json"];
  for (const name of files)
    fs.writeFileSync(info.outputPath("build", name), name);
  const server = createPreview(root, "/ai-gateway/").listen(0, "127.0.0.1");
  try {
    await once(server, "listening");
    fs.rmSync(root, { recursive: true });
    const base = "http://127.0.0.1:" + server.address().port;
    for (const name of files) {
      const prefix = name.endsWith(".json") ? "/.well-known/" : "/";
      const response = await request.get(base + prefix + name);
      expect(response.status()).toBe(200);
      expect(await response.text()).toBe(name);
    }
  } finally {
    server.close();
  }
});
