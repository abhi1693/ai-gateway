import type {
  Alias,
  CacheSettings,
  Defaults,
  WorkspaceCaching,
  WorkspaceInfo,
} from "@/lib/api/generated";

export const policies = {
  off: "Off",
  opt_in: "Selected aliases",
  on: "On by default",
};
export const modes = {
  exact: "Exact responses",
  deduplicate: "Deduplicate only",
};
type Layer = "response" | "prompt";
type Source = "gateway" | "account" | "workspace";
type LayerPolicy = { value: keyof typeof policies; source: Source };
export type EffectiveDefaults = Record<Layer, LayerPolicy> & {
  mode: keyof typeof modes;
  ttl: number;
};

export function gateway(config: CacheSettings): EffectiveDefaults {
  return {
    response: {
      value: config.response_cache_policy ?? "opt_in",
      source: "gateway",
    },
    prompt: {
      value: config.prompt_cache_policy ?? "opt_in",
      source: "gateway",
    },
    mode: config.response_cache_mode ?? "exact",
    ttl: config.response_cache_ttl_seconds ?? 300,
  };
}

export function apply(
  parent: EffectiveDefaults,
  draft: Defaults,
  source: Source,
): EffectiveDefaults {
  function layer(k: Layer): LayerPolicy {
    const value = draft[k];
    if (parent[k].value === "off" || !value || value === "inherit")
      return parent[k];
    return { value, source };
  }
  return {
    response: layer("response"),
    prompt: layer("prompt"),
    mode: draft.mode ?? parent.mode,
    ttl: draft.ttl_seconds ?? parent.ttl,
  };
}

export function workspace(config: WorkspaceCaching) {
  return apply(
    apply(gateway(config.gateway), config.account, "account"),
    config.defaults,
    "workspace",
  );
}

export function sourceOf({ value, source }: LayerPolicy) {
  if (value === "off") return "Disabled by " + source;
  return source === "workspace" ? "This workspace" : "From " + source;
}

export function connectionName(
  config: WorkspaceCaching,
  id = config.connection_id,
) {
  return config.connections.find((c) => c.id === id)?.name ?? "Unavailable";
}

export function aliasHref(name: string) {
  return "/aliases/" + name + "/edit#caching";
}

export function cacheHref(id: string) {
  return "/caching/" + id;
}

function needsSearch(alias: Alias) {
  return alias.web_search === "enable" || alias.require_search === true;
}

export function effective(alias: Alias, config: WorkspaceCaching) {
  const parent = workspace(config);
  const { response, prompt } = alias.cache ?? {};
  function enabled(k: Layer) {
    const value = alias.cache?.[k]?.policy ?? "inherit";
    return (
      alias.enabled !== false &&
      parent[k].value !== "off" &&
      (value === "on" || (value === "inherit" && parent[k].value === "on"))
    );
  }
  const connection = response?.connection_id || config.connection_id;
  const search = needsSearch(alias);
  const usePrompt = !search && enabled("prompt");
  return {
    search,
    response:
      !search && !alias.decision && !alias.evaluator && enabled("response"),
    prompt: usePrompt,
    writes: usePrompt && !!prompt?.allow_explicit_writes,
    mode: response?.mode ?? parent.mode,
    ttl: response?.ttl_seconds ?? parent.ttl,
    connection,
  };
}

type Effective = ReturnType<typeof effective>;

// A child can only narrow the entry policy. Disabled or pinned-out branches
// cannot be selected. Keep sibling restrictions on their own paths.
export function paths(
  alias: Alias,
  graph: WorkspaceInfo["aliases"],
  entry: Effective,
) {
  const rows: { path: string; policy: Effective }[] = [];
  function walk(
    row: Alias,
    value: Effective,
    names: string[],
    pin?: string | null,
  ) {
    if (names.length >= 4) return;
    for (const target of row.targets) {
      if (
        target.enabled === false ||
        (pin && target.model && pin !== target.model)
      )
        continue;
      const model = target.model || pin;
      const id = target.alias;
      if (!id) {
        if (target.connection)
          rows.push({
            path: [...names, target.connection + "/" + (model || "*")].join(
              " → ",
            ),
            policy: value,
          });
        continue;
      }
      if (
        names.includes(id) ||
        !Object.hasOwn(graph, id) ||
        graph[id].enabled === false
      )
        continue;
      const child = graph[id];
      const { response, prompt } = child.cache ?? {};
      const search = value.search || needsSearch(child);
      const usePrompt = !search && value.prompt && prompt?.policy !== "off";
      walk(
        child,
        {
          ...value,
          search,
          response:
            !search &&
            value.response &&
            response?.policy !== "off" &&
            (!response?.connection_id ||
              response.connection_id === value.connection),
          mode: response?.mode === "deduplicate" ? response.mode : value.mode,
          ttl: Math.min(value.ttl, response?.ttl_seconds ?? value.ttl),
          prompt: usePrompt,
          writes:
            usePrompt &&
            value.writes &&
            prompt?.allow_explicit_writes !== false,
        },
        [...names, id],
        model,
      );
    }
  }
  if (alias.targets.some((t) => t.alias)) walk(alias, entry, []);
  return rows;
}

// Compare the actual target policies, not their parent. A single restricted
// path has one concrete result, even when the entry allows more.
export function summarize(
  alias: Alias,
  graph: WorkspaceInfo["aliases"],
  config: WorkspaceCaching,
) {
  const entry = effective(alias, config);
  const nested = paths(alias, graph, entry);
  const options = nested.length ? nested.map((r) => r.policy) : [entry];
  const policy = options[0];
  const varies = options.some(
    (p) =>
      p.response !== policy.response ||
      (p.response &&
        (p.mode !== policy.mode ||
          (p.mode === "exact" && p.ttl !== policy.ttl))),
  );
  const promptVaries = options.some((p) => p.prompt !== policy.prompt);
  const writeVaries = options.some((p) => p.writes !== policy.writes);
  const kept = options.some((p) => p.response && p.mode === "exact");
  return { entry, policy, nested, varies, promptVaries, writeVaries, kept };
}

export function describe(value: Effective) {
  if (value.search) return "Live search · No cache reuse";
  let response = "Responses off";
  if (value.response) {
    response =
      value.mode === "deduplicate"
        ? modes.deduplicate
        : "Exact · " + duration(value.ttl);
  }
  let prompt = "Prompt reuse off";
  if (value.prompt)
    prompt = value.writes ? "Prompt writes allowed" : "Prompt reuse on";
  return response + " · " + prompt;
}

export function duration(seconds: number) {
  function quantity(count: number, unit: string) {
    return count + " " + unit + (count === 1 ? "" : "s");
  }
  if (seconds % 3600 === 0) return quantity(seconds / 3600, "hour");
  if (seconds % 60 === 0) return quantity(seconds / 60, "minute");
  return quantity(seconds, "second");
}

export const KiB = 1024,
  MiB = KiB * KiB;
export function bytes(n: number) {
  if (n < KiB) return n + " B";
  const unit = n >= MiB ? MiB : KiB;
  return (
    (n / unit).toLocaleString("en-US", { maximumFractionDigits: 2 }) +
    (unit === MiB ? " MiB" : " KiB")
  );
}

export function validTTL(value?: number | null) {
  return (
    value == null || (Number.isInteger(value) && value >= 1 && value <= 86400)
  );
}
