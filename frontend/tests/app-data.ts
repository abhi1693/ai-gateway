import type {
  AccountInfo,
  ActivityReport,
  BrowserAccounts,
  Registration,
  ModelRegistry,
  CostReport,
  CostControls,
  Authorization,
  Challenge,
  ErrorDetail,
  OpenRouterAuthorization,
  Progress,
  ProviderChoice,
  ProviderInfo,
  ProviderUsage,
  WorkspaceInfo,
  TokenInfo,
} from "@/lib/api/generated";

const owner = "0123456789abcdef0123456789abcdef";
const session = "a".repeat(32);
const csrf = "browser-fixture";
const now = Math.floor(Date.now() / 1000);

export function account(): AccountInfo {
  return {
    accounts: [
      {
        id: session,
        name: "River",
        email: null,
        expires: now + 3600,
        label: null,
      },
    ],
    csrf_token: csrf,
    active_account: session,
    name: "River",
    email: null,
    workspaces: [
      {
        id: owner,
        name: "Studio",
        description: "",
        is_default: true,
        version: 1,
        created: now,
        token_count: 0,
        model_catalog_minutes: 30,
      },
    ],
  };
}

function choice(id: string, name: string, base_url: string): ProviderChoice {
  return { id, name, base_url, methods: ["oauth", "api_key"], icon: id };
}

export function workspace(): WorkspaceInfo {
  return {
    owner,
    csrf_token: csrf,
    revision: 7,
    aliases: {},
    circuits: {},
    connection_ids: {},
    disabled: {},
    features: {},
    managed_accounts: [],
    native_projects: [],
    provider_catalog: [
      choice("openai", "OpenAI", "https://api.openai.com/v1"),
      choice(
        "gemini",
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai",
      ),
      choice("xai", "xAI (Grok)", "https://api.x.ai/v1"),
      choice("openrouter", "OpenRouter", "https://openrouter.ai/api/v1"),
    ],
    providers: {},
    projects: {},
    pins: {},
    quota_caps: {},
    quota_tracking: {},
    rules: {},
    subscriptions: ["personal"],
    codex: true,
    tokens: [],
    feature_defaults: {
      streaming: true,
      web_search: true,
      reasoning_effort: true,
      structured_output: true,
      image_generation: true,
      image_mask: true,
      image_references: true,
      image_editing: true,
    },
  };
}

export function oauthAccount(provider: string): ProviderInfo {
  const entry = workspace().provider_catalog.find((c) => c.id === provider);
  if (!entry?.base_url) throw new Error("Unknown OAuth provider");
  return {
    provider_id: provider,
    provider_name: entry.name,
    oauth: provider,
    base_url: entry.base_url,
    concurrency: 8,
    has_key: false,
    video_generation: provider === "openrouter" ? true : null,
  };
}

export const usage: ProviderUsage = {
  day: { requests: 1, tokens: 25, unreported: 0 },
  month: { requests: 2, tokens: 40, unreported: 0 },
  last_used: null,
  quota: null,
  subscription: false,
};
export const challenge: Challenge = {
  attempt: "device-1",
  code: "SAMPLE",
  verification_url: "https://authorize.invalid/device",
};
export const connected: Progress = { status: "connected" };
export const waiting: Progress = { status: "waiting" };
export const authorization: Authorization = {
  url: "https://authorize.invalid/approve",
};
export const approval: OpenRouterAuthorization = {
  ...authorization,
  attempt: "browser-1",
};
export const error = (detail: string): ErrorDetail => ({ detail });

export function signedIn(): AccountInfo {
  const identity = account();
  const active = identity.accounts[0];
  identity.accounts.push(
    {
      ...active,
      id: "b".repeat(32),
      name: null,
      email: "second@example.org",
      label: "Studio",
    },
    {
      ...active,
      id: "c".repeat(32),
      name: null,
      email: "personal@example.org",
    },
    { ...active, id: "d".repeat(32), name: null },
  );
  return identity;
}

export function signedOut(): BrowserAccounts {
  return {
    accounts: signedIn().accounts,
    active_account: null,
    csrf_token: csrf,
  };
}

export function registration(redirect: string): Registration {
  return { redirect };
}

export function accountQuota(now: number): ProviderUsage {
  return {
    ...usage,
    subscription: true,
    last_used: now - 1,
    quota: {
      source: "subscription",
      checked_at: now,
      reset_credits: 0,
      ordinary_usage_allowed: false,
      plan: "plus",
      model: "chat",
      windows: [
        {
          label: "codex",
          minutes: 10080,
          used_percent: 95,
          resets_at: now + 2 * 86400,
        },
        {
          label: "codex",
          minutes: 300,
          used_percent: 33,
          resets_at: now + 3660,
        },
        {
          label: "Burst",
          minutes: 5,
          remaining: 12,
          limit: 50,
          resets_at: now + 120,
        },
        { label: "Requests", remaining: 7, limit: 100, resets_at: now - 20 },
        { label: "Tokens", limit: 500 },
        {
          label: "Pro",
          minutes: 1440,
          used_percent: 100,
          resets_at: now + 90060,
        },
        {
          label: "Pro",
          minutes: 1440,
          used_percent: 10,
          resets_at: now + 90060,
        },
      ],
    },
  };
}

export const controls: CostControls = {
  budgets: [],
  subjects: { workspace: { [owner]: "Studio" } },
};

export const costs: CostReport = {
  as_of: now,
  days: [],
  detail_since: now - 86400,
  history_since: now - 86400,
  start: now - 86400,
  end: now,
  groups: [],
  incomplete: false,
  previous: null,
  current: {
    accepted: 0,
    api_tokens: 0,
    calls: 0,
    classifiers: "0",
    completed: 0,
    estimated: "0",
    evaluation: "0",
    evaluators: "0",
    failed: "0",
    internal: null,
    internal_samples: 0,
    known: "0",
    local: 0,
    local_tokens: 0,
    mean_ms: null,
    metered: 0,
    pending: 0,
    per_accepted: null,
    per_completed: null,
    priced: 0,
    rated: 0,
    recovered: 0,
    reported: "0",
    reserved: "0",
    retries: "0",
    savings: null,
    subscription: 0,
    subscription_tokens: 0,
    unresolved: 0,
  },
};

export const registry: ModelRegistry = {
  revision: "sample",
  published: now,
  providers: [],
  models: [],
};

export function token(fields: Partial<TokenInfo> = {}): TokenInfo {
  return {
    id: "notebook",
    project: "default",
    created: now - 600,
    last_used: null,
    name: "Notebook",
    pending: false,
    policy: {},
    status: "active",
    requests: 0,
    used: 0,
    unreported: 0,
    ...fields,
  };
}

export const decisionProvider: ProviderInfo = {
  provider_id: "typesafe",
  provider_name: "TypeSafe",
  base_url: "https://api.typesafe.ai/v1",
  oauth: null,
  has_key: true,
  concurrency: 8,
  video_generation: null,
};

export function unmeteredActivity(): ActivityReport {
  const current = {
    requests: 1,
    calls: 1,
    completed: 1,
    cache_input: 0,
    cached_tokens: 0,
    decision_hits: 0,
    estimated_usd: null,
    input_tokens: 0,
    lookups: 0,
    output_tokens: 0,
    priced: 0,
    reported: 0,
    retries: 0,
    subscriptions: 1,
    tokens: 0,
  };
  return {
    current,
    previous: null,
    as_of: now,
    start: now - 86400,
    trend: [],
    model_totals: [],
    models: [
      { ...current, id: "chat", name: "Chat", workspace_id: owner, trend: [] },
    ],
    tokens: [{ ...current, id: "beta", name: "Nightly", workspace_id: owner }],
    workspaces: [
      { ...current, id: owner, name: "Studio", workspace_id: owner },
    ],
  };
}
