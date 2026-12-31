import type {
  AccountModel,
  Catalog,
  CatalogDetails,
  Insight,
  Revision,
  Overrides,
  Facts,
  ImageProfile,
  LocalModel,
  ModelRegistry,
  PublishedOffering,
  PublicPrices,
  RegisteredModel,
  RegisteredProvider,
  WorkspaceCatalog,
} from "@/lib/api/generated";
import { registry, workspace } from "./app-data";

const source = "https://docs.example.org/models";
const checked = registry.published;
export const publicListing: CatalogDetails = {
  checked,
  status: "deprecated",
  canonical_id: "vendor/dialog",
  retirement: "2031-04-12",
  replacements: ["canvas", "dialog-next"],
  capabilities: ["reasoning", "structured_outputs", "tools"],
  parameters: ["temperature", "max_completion_tokens"],
  reasoning_efforts: ["low", "high"],
};
export const publishedPrices: PublicPrices = {
  source: "AI Model Catalog",
  expires: checked + 21600,
  operation: "chat",
  rates: [
    { direction: "input", usd: 0.19 },
    { direction: "output", usd: 1.5 },
  ],
};
export const batchPrices: PublicPrices = {
  ...publishedPrices,
  source: "genai-prices",
  rates: [
    { direction: "input", usd: 0.08, tier: "batch" },
    { direction: "output", usd: 0.7, tier: "batch" },
  ],
};
const image: ImageProfile = {
  image_backend: "openai_images",
  image_editing: true,
  image_mask: true,
  image_references: true,
  image_qualities: ["high"],
  image_sizes: ["1024x1024"],
  image_output_formats: ["png", "webp"],
};

function provider(
  id: string,
  name: string,
  kind: RegisteredProvider["kind"],
): RegisteredProvider {
  return {
    id,
    name,
    kind,
    description: name + " provider",
    docs: source,
    homepage: "https://example.org",
    methods: kind === "local" ? ["keyless"] : ["api_key"],
  };
}

function offer(
  id: string,
  facts: Partial<Facts> = {},
  fields: Partial<PublishedOffering> = {},
): PublishedOffering {
  return {
    id,
    channel: "api",
    source,
    implemented: true,
    media: [],
    provider: "openai",
    reviewed: "2025-12-01",
    upstream_id: id,
    facts: {
      name: id,
      description: "A test listing",
      operation: "chat",
      protocols: ["chat"],
      inputs: ["text"],
      outputs: ["text"],
      ...facts,
    },
    ...fields,
  };
}

function model(
  name: string,
  ...offerings: PublishedOffering[]
): RegisteredModel {
  const id = name.toLowerCase();
  return {
    name,
    id,
    creator: "OpenAI",
    description: name + " description",
    canonical_id: "studio/" + id,
    offerings,
  };
}

const retirement = {
  shutdown: "2030-02-25",
  source,
  replacements: ["canvas", "unpublished"],
};
const conversation = offer(
  "dialog",
  {
    structured: true,
    reasoning: true,
    batch: true,
    context: 128000,
    inputs: ["text", "image", "application/pdf"],
    outputs: ["text", "audio"],
    prices: [
      { direction: "input", usd: 0.75 },
      { direction: "output", usd: 2.5 },
    ],
    retirement,
    status: "preview",
    notes: "Preview region only",
  },
  {
    media: [
      {
        operation: "image",
        method: "openai_responses_image",
        image: { ...image, image_backend: "openai_responses_image" },
      },
      {
        operation: "video",
        method: "openai_hosted",
        durations: [4, 5, 6, 7],
        ratios: ["16:9"],
      },
    ],
  },
);

const canvas = offer(
  "canvas",
  {
    operation: "image",
    edits: true,
    mask: true,
    references: true,
    inputs: ["text", "image"],
    outputs: ["image"],
    prices: [
      {
        medium: "image",
        direction: "output",
        unit: "image",
        usd: 0.04,
        quality: "high",
      },
    ],
  },
  { media: [{ operation: "image", method: "openai_images", image }] },
);

const motion = offer(
  "motion",
  {
    operation: "video",
    outputs: ["video"],
    durations: [2, 4],
    ratios: ["1:1"],
    prices: [
      {
        medium: "video",
        direction: "output",
        unit: "second",
        usd: 0.1,
        variable: true,
      },
    ],
  },
  {
    provider: "openrouter",
    media: [{ operation: "video", method: "video", durations: [2, 4] }],
  },
);

export const catalog: ModelRegistry = {
  ...registry,
  providers: [
    provider("openai", "OpenAI", "direct"),
    provider("openrouter", "OpenRouter", "gateway"),
    provider("ollama", "Ollama", "local"),
    provider("vllm", "vLLM", "local"),
    { ...provider("studio", "Studio", "host"), methods: [] },
  ],
  models: [
    model(
      "Dialog",
      conversation,
      offer("trial", {}, { provider: "openrouter", implemented: false }),
    ),
    model("Canvas", canvas),
    model("Motion", motion),
    model(
      "Listen",
      offer("listen", {
        operation: "transcription",
        inputs: ["audio"],
        prices: [
          { medium: "audio", direction: "input", unit: "minute", usd: 0.015 },
        ],
      }),
    ),
    model(
      "Speak",
      offer("speak", {
        operation: "audio",
        outputs: ["audio"],
        prices: [
          { direction: "input", unit: "character", usd: 10 },
          { direction: "output", medium: "audio", usd: 20 },
        ],
      }),
    ),
    model(
      "Vector",
      offer("vector", {
        operation: "embedding",
        outputs: ["embedding"],
        dimensions: 512,
        prices: [{ direction: "input", usd: 0.2 }],
      }),
    ),
    model(
      "Classic",
      offer(
        "classic",
        { retirement, prices: [{ direction: "input", usd: 1 }] },
        { channel: "subscription" },
      ),
    ),
    model(
      "Vista",
      offer(
        "vista",
        {
          operation: "video",
          outputs: ["video"],
          durations: [2, 4],
          ratios: ["16:9"],
        },
        { provider: "studio", implemented: false },
      ),
    ),
    model(
      "Basic",
      offer("basic", { prices: [{ direction: "input", usd: 1 }] }),
      offer(
        "basic-plus",
        { prices: [{ direction: "input", usd: 2 }] },
        { provider: "openrouter" },
      ),
    ),
  ],
};

export const local: LocalModel = {
  model: "Local",
  account: "lab",
  workspace_id: workspace().owner,
  workspace: "Studio",
  provider: "ollama",
  checked,
  context: null,
  enabled: true,
  inputs: null,
  outputs: null,
  structured: null,
  reasoning: null,
};

const account: AccountModel = {
  name: "main",
  enabled: true,
  checked,
  model: "dialog",
  operations: ["chat", "video", "image"],
  inputs: ["text"],
  outputs: ["text"],
  structured: true,
  reasoning: false,
  image: {
    ...image,
    image_editing: false,
    image_references: false,
    image_mask: false,
  },
};

export const inventory: WorkspaceCatalog = {
  revision: catalog.revision,
  local_models: [local],
  accounts: {
    dialog: [account, { ...account, enabled: false, name: "disabled" }],
    canvas: [{ ...account, model: "canvas", image, operations: ["image"] }],
    motion: [
      {
        ...account,
        name: "film",
        model: "motion",
        operations: ["video"],
        enabled: false,
      },
    ],
  },
  activity: {
    dialog: ["chat", "video"].map((operation, i) => ({
      operation,
      role: "answer",
      average_ms: 450,
      calls: 3,
      successes: 2,
      through: checked,
      p95_upper_ms: i ? null : 900,
      offering_id: "dialog",
    })),
  },
};

export function saved(revision: number): Revision {
  return { revision };
}

function facts(changes: Partial<Insight> = {}): Insight {
  return {
    values: { context: 8192, input_usd: 1, output_usd: 3 },
    sources: {},
    times: {},
    windows: {},
    stale: [],
    endpoints: {},
    overrides: {},
    subscription: false,
    ...changes,
  };
}

export function models(overrides: Overrides = {}): Catalog[] {
  return [
    {
      source: "provider/main",
      checked,
      models: {
        "vendor/chat": "available",
        image: "available",
        paid: "available",
        tiered: "available",
        archived: "hidden",
      },
      defaults: ["vendor/chat"],
      insights: {
        "vendor/chat": facts({
          overrides,
          values: {
            context: 8192,
            structured_outputs: true,
            web_search: false,
          },
        }),
        image: facts({ image_profile: image, values: { output_text: false } }),
        paid: facts({
          values: { request_usd: 0.05, input_usd: 0, output_usd: 0 },
        }),
        tiered: facts({
          values: {},
          public_prices: {
            source: "Studio",
            expires: checked + 3600,
            rates: [
              {
                direction: "input",
                medium: "text",
                min_context: 10000,
                unit: "token",
                usd: 3,
              },
            ],
          },
        }),
      },
    },
    {
      source: "subscription/personal",
      checked,
      models: { astra: "available" },
      insights: {
        astra: facts({ subscription: true, values: { context: 32000 } }),
      },
    },
  ];
}

export function accountInventory(
  name: string,
  names: string[] = [],
): Catalog[] {
  return [
    {
      source: "provider/" + name,
      models: Object.fromEntries(names.map((id) => [id, "available"])),
    },
  ];
}
