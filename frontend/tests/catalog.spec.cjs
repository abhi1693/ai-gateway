const { test, expect } = require("./screen.cjs");
const {
  catalog,
  inventory,
  local,
  models,
  accountInventory,
  publicListing,
  publishedPrices,
} = require("./catalog-data.ts");
const { choose } = require("./combobox.cjs");
const { oauthAccount } = require("./app-data.ts");

const accountCatalog = "**/api/account/catalog";
const workspaceCatalog = "**/api/workspace/catalog";
const localCatalog = "**/api/account/catalog/local";

test.beforeEach(async ({ app, page }) => {
  app.data.providers.main = oauthAccount("openai");
  app.data.subscriptions = [];
  await page.route(accountCatalog, (route) => route.fulfill({ json: catalog }));
  await page.route(workspaceCatalog, (route) =>
    route.fulfill({ json: inventory }),
  );
  await page.route(localCatalog, (route) => route.fulfill({ json: [local] }));
});

function filter(page, name, value) {
  return choose(page.getByRole("combobox", { name, exact: true }), value);
}

function result(page, name) {
  return page
    .getByRole("row")
    .filter({ has: page.getByRole("link", { name, exact: true }) });
}

test("published specifications refresh catalog prices and retirement without changing availability", async ({
  page,
  app,
}) => {
  const data = structuredClone(catalog);
  const dialog = data.models.find((model) => model.id === "dialog");
  Object.assign(dialog.offerings[0], {
    catalog: publicListing,
    public_prices: publishedPrices,
  });
  await page.route(accountCatalog, (route) => route.fulfill({ json: data }));
  await app.open("/models");
  const row = result(page, "Dialog");
  await expect(row).toContainText("1 enabled");
  await expect(row).toContainText("$0.19 / $1.50");
  await row.getByRole("link", { name: "Dialog", exact: true }).click();
  await expect(page.getByText(/Scheduled shutdown.*2031/)).toBeVisible();
  await expect(page.getByText("dialog-next", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Pricing · AI Model Catalog" }),
  ).toBeVisible();
  await expect(page.getByText(/\$0\.19 .*1M tokens/)).toBeVisible();
  await page.getByText("Provider specifications", { exact: true }).click();
  await expect(
    page.getByText("temperature, max_completion_tokens"),
  ).toBeVisible();
});

test("the table distinguishes past shutdowns from future ones and flat from tiered prices", async ({
  page,
  app,
}) => {
  const data = structuredClone(catalog);
  const vector = data.models.find((model) => model.id === "vector")
    .offerings[0];
  vector.public_prices = {
    ...publishedPrices,
    operation: "embedding",
    rates: [
      { direction: "input", usd: 1, max_context: 5000 },
      { direction: "input", usd: 2, min_context: 5001 },
    ],
  };
  const motion = data.models.find((model) => model.id === "motion")
    .offerings[0];
  motion.catalog = {
    ...publicListing,
    status: "retired",
    retirement: "2025-01-15",
    replacements: [],
  };
  await page.route(accountCatalog, (route) => route.fulfill({ json: data }));
  await app.open("/models");
  await expect(result(page, "Motion")).toContainText("Retired");
  await expect(result(page, "Vector")).toContainText("Tiered rates");
  await result(page, "Motion")
    .getByRole("link", { name: "Motion", exact: true })
    .click();
  await expect(page.getByText("Retired · Jan 15, 2025")).toBeVisible();
});

test("a stale inventory is hidden until both catalog revisions agree", async ({
  page,
  app,
}) => {
  const refresh = Promise.withResolvers();
  let reads = 0;
  await page.route(workspaceCatalog, async (route) => {
    if (++reads === 1) {
      return route.fulfill({
        json: {
          ...inventory,
          revision: "earlier",
          local_models: [{ ...local, model: "Old model" }],
        },
      });
    }
    await refresh.promise;
    return route.fulfill({ json: inventory });
  });
  try {
    await app.open("/models");
    await expect.poll(() => reads).toBeGreaterThan(1);
    await expect(
      page.getByText("Checking workspace availability…"),
    ).toBeVisible();
    await expect(result(page, "Dialog")).toContainText("Checking");
    await expect(result(page, "Old model")).toHaveCount(0, { timeout: 1500 });
  } finally {
    refresh.resolve();
  }
  await expect(result(page, "Local")).toContainText("Enabled");
  await expect(result(page, "Dialog")).toContainText("1 enabled");
});

test("enabled filters require all requested features on one account and path", async ({
  page,
  app,
}) => {
  await app.open("/models");
  await expect(result(page, "Dialog")).toContainText("1 enabled");
  await expect(result(page, "Motion")).toContainText("Disabled");
  await filter(page, "Availability", "workspace");
  await expect(result(page, "Motion")).toHaveCount(0);
  await app.button("Filters").click();
  await filter(page, "Capability", "structured");
  await expect(result(page, "Dialog")).toBeVisible();
  await filter(page, "Capability", "reasoning");
  await expect(page.getByText(/No matching models/)).toBeVisible();
  await filter(page, "Capability", "edits");
  await expect(result(page, "Canvas")).toBeVisible();
  await expect(result(page, "Dialog")).toHaveCount(0);
  await filter(page, "Capability", "references");
  await expect(result(page, "Canvas")).toBeVisible();
  await filter(page, "Capability", "mask");
  await filter(page, "Input", "image");
  await expect(result(page, "Canvas")).toBeVisible();
  await expect(result(page, "Dialog")).toHaveCount(0);
  await app.button("Clear filters").click();
  await filter(page, "Model task", "chat");
  await filter(page, "Availability", "workspace");
  await filter(page, "Output", "audio");
  await expect(result(page, "Dialog")).toHaveCount(0);
  await filter(page, "Output", "text");
  await expect(result(page, "Dialog")).toBeVisible();
  await filter(page, "Input", "image");
  await expect(result(page, "Dialog")).toHaveCount(0);
});

test("the catalog distinguishes variable, partial, unknown and subscription prices", async ({
  page,
  app,
}) => {
  await app.account("models");
  for (const [name, text] of [
    ["Local", "Not reported"],
    ["Dialog", "$0.75 / $2.50"],
    ["Dialog", "partial"],
    ["Dialog", "Some listings retiring"],
    ["Canvas", "per image"],
    ["Speak", "$20.00"],
    ["Listen", "per minute"],
    ["Vector", "per 1M input tokens"],
    ["Motion", "$0.10*"],
    ["Classic", "Subscription"],
    ["Classic", "Scheduled for retirement"],
    ["Vista", "Reference only"],
    ["Basic", "Varies by listing"],
  ]) {
    await expect(result(page, name)).toContainText(text);
  }
  await filter(page, "Availability", "subscription");
  await expect(result(page, "Classic")).toBeVisible();
  await expect(result(page, "Local")).toHaveCount(0);
  await filter(page, "Availability", "local");
  await expect(result(page, "Local")).toBeVisible();
  await expect(result(page, "Dialog")).toHaveCount(0);
  await filter(page, "Availability", "supported");
  await app.button("Filters").click();
  await filter(page, "Capability", "batch");
  await expect(page.getByText(/No matching models/)).toBeVisible();
  await app.button("Clear filters").click();
  await filter(page, "Catalog provider", "openai");
  await filter(page, "Availability", "api");
  await filter(page, "Model task", "video");
  await expect(result(page, "Dialog")).toBeVisible();
  await expect(result(page, "Dialog")).not.toContainText("$0.75");
});

test("workspace details separate published capabilities, enabled accounts and real activity", async ({
  page,
  app,
}) => {
  await app.open("/models/catalog/dialog");
  await expect(
    page.getByText("Editing available", { exact: false }),
  ).toBeVisible();
  await expect(page.getByText("4–7 seconds")).toBeVisible();
  await expect(page.getByText("16:9")).toBeVisible();
  await expect(page.getByText(/Formats · PNG, WEBP/)).toBeVisible();
  await expect(page.getByRole("link", { name: "Canvas" })).toHaveAttribute(
    "href",
    /models\/catalog\/canvas$/,
  );
  await expect(page.getByText("unpublished")).toBeVisible();
  await expect(
    page.getByRole("link", { name: "main", exact: true }),
  ).toBeVisible();
  await expect(page.getByText("Disabled", { exact: true })).toBeVisible();
  await expect(page.getByText("≤ 900 ms")).toBeVisible();
  await expect(page.getByText("> 10 min")).toBeVisible();
});

test("local provider shows only its own models with links back to their workspace", async ({
  page,
  app,
}) => {
  await app.account("providers/ollama");
  await expect(result(page, "Local")).toContainText("Studio · lab");
  await expect(
    page.getByRole("link", { name: "Local", exact: true }),
  ).toHaveAttribute("href", new RegExp(app.workspaceRoot + "/models/"));
  await expect(result(page, "Dialog")).toHaveCount(0);
});

test("workspace providers distinguish connected, disabled and unconfigured listings", async ({
  page,
  app,
}) => {
  await app.open("/providers");
  await expect(result(page, "OpenAI")).toContainText("1 connected");
  await expect(result(page, "OpenRouter")).toContainText("Add account");
  await expect(result(page, "Studio")).toContainText("Disabled here");
  await filter(page, "Provider type", "local");
  await expect(result(page, "vLLM")).toContainText("Local catalog");
  await expect(result(page, "OpenAI")).toHaveCount(0);
});

for (const [section, path] of [
  ["models", "/models/catalog/"],
  ["providers", "/providers/"],
]) {
  test(
    "an unavailable " + section + " profile links to the right workspace list",
    async ({ page, app }) => {
      await app.open(path + "missing");
      await expect(
        page.getByRole("heading", { name: "Record unavailable" }),
      ).toBeVisible();
      await expect(
        page.getByRole("link", { name: "Back to list" }),
      ).toHaveAttribute("href", app.workspaceRoot + "/" + section);
    },
  );
}

test("a failed catalog load reports a problem instead of an empty list", async ({
  page,
  app,
}) => {
  await page.route(accountCatalog, (route) => route.fulfill({ status: 500 }));
  await app.account("models");
  await expect(
    page.getByText(/The model catalog couldn’t be loaded/),
  ).toBeVisible();
  await expect(page.getByText(/No matching models/)).toHaveCount(0);
});

test("local and workspace availability failures keep published listings visible", async ({
  page,
  app,
}) => {
  await page.route(localCatalog, (route) => route.fulfill({ status: 500 }));
  await app.account("models");
  await expect(app.error("Couldn’t refresh self-hosted models")).toBeVisible();
  await expect(result(page, "Dialog")).toContainText("Supported");
  await app.snapshot();
  await page.route(workspaceCatalog, (route) => route.fulfill({ status: 500 }));
  await app.open("/models");
  await expect(
    app.error("Workspace availability couldn’t be checked"),
  ).toBeVisible();
  await expect(result(page, "Dialog")).toContainText("Checking");
});

test("a failed background update keeps the last published catalog", async ({
  page,
  app,
}) => {
  await page.clock.install();
  await app.account("providers");
  await expect(result(page, "OpenAI")).toBeVisible();
  await page.route(accountCatalog, (route) => route.fulfill({ status: 500 }));
  await page.clock.fastForward(300001);
  await expect(app.error("Showing the last loaded catalog")).toBeVisible();
  await expect(result(page, "OpenAI")).toBeVisible();
});

test("a provider profile keeps its provider filter when clearing a search", async ({
  page,
  app,
}) => {
  await app.open("/providers/openai");
  await expect(
    page.getByRole("link", { name: "Manage accounts (1)" }),
  ).toBeVisible();
  const search = page.getByLabel("Search models");
  await search.fill("canvas");
  await expect(result(page, "Canvas")).toBeVisible();
  await expect(result(page, "Dialog")).toHaveCount(0);
  await app.button("Clear filters").click();
  await expect(search).toHaveValue("");
  await expect(result(page, "Dialog")).toBeVisible();
  await expect(result(page, "Motion")).toHaveCount(0);
});

test("account profiles offer workspace access without leaking workspace inventory", async ({
  page,
  app,
}) => {
  await app.account("models/motion");
  await expect(
    page.getByRole("link", { name: "Open a workspace to check access" }),
  ).toBeVisible();
  await expect(
    page.getByText("Requires video enabled on this account."),
  ).toBeVisible();
  await expect(page.getByText("2, 4 seconds")).toBeVisible();
  await expect(page.getByText("Disabled", { exact: true })).toHaveCount(0);
  await app.snapshot();
  await app.account("providers/vllm");
  await expect(
    page.getByText(/Models appear here after a successful inventory refresh/),
  ).toBeVisible();
});

test("a published listing with no workspace inventory offers account setup", async ({
  page,
  app,
}) => {
  await app.open("/models/catalog/vector");
  await expect(
    page.getByText(/No matching model in this workspace/),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Manage accounts" }),
  ).toHaveAttribute("href", /connections\?provider=openai$/);
  await expect(
    page.getByText(/No measured calls for these offerings/),
  ).toBeVisible();
});

function connectLocal(app) {
  app.data.provider_catalog.push({
    id: "ollama",
    name: "Ollama",
    methods: ["keyless"],
    icon: "ollama",
    local: true,
    base_url: null,
  });
  app.data.providers.lab = {
    provider_name: "Ollama",
    provider_id: "ollama",
    has_key: false,
    oauth: null,
    base_url: "https://lab.invalid",
    concurrency: 4,
  };
}

test("self-hosted provider links distinguish connected and missing workspace accounts", async ({
  page,
  app,
}) => {
  connectLocal(app);
  await page.route("**/api/workspace/models?*", (route) =>
    route.fulfill({
      json: [{ source: "provider/lab", models: { Local: "available" } }],
    }),
  );
  await app.open("/providers/ollama");
  await expect(
    page.getByRole("link", { name: "Local", exact: true }),
  ).toBeVisible();
  await expect(page.getByText("lab/Local", { exact: true })).toBeVisible();
  await app.snapshot();
  await app.open("/providers/vllm");
  await expect(
    page.getByRole("link", { name: "View workspace models" }),
  ).toHaveAttribute("href", /models\?view=workspace$/);
});

test("provider reference data separates disabled services from unpriced API listings", async ({
  page,
  app,
}) => {
  await app.open("/models/catalog/classic");
  await expect(page.getByText(/Subscription quota applies/)).toBeVisible();
  await app.snapshot();
  await app.open("/models/catalog/vista");
  await expect(page.getByText(/No verified price/)).toBeVisible();
  await expect(page.getByText("2, 4 seconds")).toBeVisible();
  await app.snapshot();
  await app.open("/models/catalog/canvas");
  await expect(page.getByText(/image · high/)).toBeVisible();
  await app.snapshot();
  const retired = structuredClone(catalog);
  retired.models[0].offerings[1].implemented = true;
  app.data.provider_catalog = app.data.provider_catalog.filter(
    (p) => p.id !== "openrouter",
  );
  await page.route(accountCatalog, (route) => route.fulfill({ json: retired }));
  await app.open("/models/catalog/dialog");
  await expect(page.getByText("This provider is disabled.")).toBeVisible();
});

test("workspace measurements sort unbounded latency after finite values", async ({
  page,
  app,
}) => {
  await app.open("/models/catalog/dialog");
  const performance = page.getByRole("region", {
    name: "workspace measurements",
  });
  const p95 = performance.getByRole("columnheader", { name: "P95 estimate" });
  await p95.getByRole("button").click();
  await expect(p95).toHaveAttribute("aria-sort", "descending");
  await expect(performance.getByRole("row").nth(1)).toContainText("> 10 min");
  await p95.getByRole("button").click();
  await expect(p95).toHaveAttribute("aria-sort", "ascending");
  await expect(performance.getByRole("row").nth(1)).toContainText("≤ 900 ms");
});

test("conditional and non-token prices never appear as unconditional input rates", async ({
  page,
  app,
}) => {
  const priced = structuredClone(catalog);
  priced.models[0].offerings[0].facts.prices = [
    { direction: "input", unit: "character", usd: 12, min_context: 128000 },
    { direction: "output", usd: 4, min_context: 128000 },
  ];
  priced.models[8].offerings = [
    {
      ...priced.models[8].offerings[0],
      facts: {
        ...priced.models[8].offerings[0].facts,
        prices: [{ direction: "input", unit: "character", usd: 7 }],
      },
    },
  ];
  await page.route(accountCatalog, (r) => r.fulfill({ json: priced }));
  await app.account("models");
  await expect(result(page, "Dialog")).toContainText(
    "per 1M text output tokens",
  );
  await expect(result(page, "Dialog")).not.toContainText("$12");
  await expect(result(page, "Basic")).toContainText("per 1M characters");
});

test("a generation-only workflow and an editable listing keep separate image capabilities", async ({
  page,
  app,
}) => {
  const data = structuredClone(catalog);
  const entry = data.models.find((model) => model.name === "Dialog");
  entry.family = "Studio";
  entry.released = "2026-06";
  const alternative = entry.offerings.find(
    (offer) => offer.provider === "openrouter",
  );
  alternative.implemented = true;
  alternative.media = [
    {
      operation: "image",
      method: "openrouter_images",
      image: {
        image_backend: "openrouter_images",
        image_editing: false,
        image_references: false,
        image_mask: false,
        image_sizes: [],
        image_qualities: [],
      },
    },
  ];
  await page.route(accountCatalog, (route) => route.fulfill({ json: data }));
  await app.account("models/dialog");
  await expect(page.getByText("Family · Studio")).toBeVisible();
  await expect(page.getByText("Released Jun 2026")).toBeVisible();
  await expect(page.getByText("Generation only")).toBeVisible();
  await expect(
    page.getByText("Editing available · References · Optional mask"),
  ).toBeVisible();
});

test("workspace image filters respect operation and input permissions", async ({
  page,
  app,
}) => {
  const data = structuredClone(inventory);
  data.local_models[0].enabled = false;
  data.local_models[0].inputs = ["text"];
  data.local_models[0].outputs = null;
  data.accounts.canvas[0].operations = ["chat"];
  await page.route(workspaceCatalog, (route) => route.fulfill({ json: data }));
  await app.open("/models");
  await expect(result(page, "Local")).toContainText("Disabled");
  await expect(result(page, "Local")).toContainText("Text");
  await expect(result(page, "Local")).toContainText("—");
  await filter(page, "Availability", "workspace");
  await expect(result(page, "Local")).toHaveCount(0);
  await filter(page, "Model task", "image");
  await expect(result(page, "Canvas")).toHaveCount(0);
  await expect(result(page, "Dialog")).toBeVisible();
  await app.button("Filters").click();
  await filter(page, "Input", "image");
  await expect(result(page, "Dialog")).toHaveCount(0);
});

test("a published model on a disabled provider never offers a connection link", async ({
  app,
  page,
}) => {
  app.data.provider_catalog = app.data.provider_catalog.filter(
    (provider) => provider.id !== "openai",
  );
  delete app.data.providers.main;
  await app.open("/models/catalog/vector");
  await expect(page.getByText("This provider is disabled.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Manage accounts" })).toHaveCount(
    0,
  );
});

test("an empty Ollama account explains that a model has to be installed", async ({
  page,
  app,
}) => {
  connectLocal(app);
  await page.route("**/api/workspace/models?*", (route) =>
    route.fulfill({ json: accountInventory("lab") }),
  );
  await app.open("/providers/ollama");
  await expect(
    page.getByText(
      /No models reported by lab\. Install a model on the Ollama server first\./,
    ),
  ).toBeVisible();
});

test("a catalog refresh failure identifies stale models and a later success restores the list", async ({
  page,
  app,
}) => {
  await page.clock.install();
  app.data.providers.main = {
    ...oauthAccount("openai"),
    has_key: true,
    oauth: null,
  };
  let refresh = 0;
  await page.route("**/api/workspace/models?*", (route) => {
    if (++refresh === 2) return route.fulfill({ status: 503, body: "" });
    return route.fulfill({
      json: refresh > 2 ? accountInventory("main", ["new-model"]) : models(),
    });
  });
  await app.open("/providers/connections/provider-main");
  const model = page.getByRole("link", { name: "vendor/chat", exact: true });
  await expect(model).toBeVisible();
  await page.clock.fastForward(301000);
  await expect(app.error(/Showing the last model list/)).toBeVisible();
  await expect(model).toBeVisible();
  await page.clock.fastForward(301000);
  await expect(
    page.getByRole("link", { name: "new-model", exact: true }),
  ).toBeVisible();
  await expect(model).toHaveCount(0);
});

test("provider sorting puts connected accounts first and treats disabled providers as empty", async ({
  app,
  page,
}) => {
  await app.open("/providers");
  const table = page.getByRole("table", { name: "providers" });
  await expect(result(page, "OpenAI")).toContainText("1 connected");
  const header = table.getByRole("columnheader", { name: "Workspace" });
  await header.getByRole("button").click();
  await expect(header).toHaveAttribute("aria-sort", "descending");
  await expect(table.getByRole("row").nth(1)).toContainText("OpenAI");
  await header.getByRole("button").click();
  await expect(header).toHaveAttribute("aria-sort", "ascending");
  await expect(table.getByRole("row").last()).toContainText("OpenAI");
});
