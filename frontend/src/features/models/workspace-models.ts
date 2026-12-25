import { compareIdentifiers } from "@/lib/compare";
import type {
  Catalog,
  Insight,
  Quota,
  WorkspaceInfo,
} from "@/lib/api/generated";
import { modelKey as key } from "@/lib/model-link";
export type Model = {
  name: string;
  provider: string;
  enabled: boolean;
  explicit: boolean;
  visible: boolean;
  defaults: string[];
  info?: Insight;
  quota?: Quota | null;
};
export function href(row: Model) {
  return "/models/" + key(row.provider, row.name);
}

export function workspaceModels(
  data: WorkspaceInfo,
  catalog: Catalog[],
  names: string[],
) {
  const entries: Model[] = [];
  for (const provider of names) {
    const sources = catalog.filter((c) => c.source.split("/")[1] === provider);
    const rules = Object.hasOwn(data.rules, provider)
      ? data.rules[provider]
      : {};
    const visible = new Set(
      sources.flatMap((c) =>
        Object.entries(c.models ?? {})
          .filter(([, status]) => status !== "hidden")
          .map(([id]) => id),
      ),
    );
    for (const name of [
      ...new Set([
        ...visible,
        ...Object.keys(rules),
        ...Object.keys(data.features[provider]?.models ?? {}),
      ]),
    ].sort(compareIdentifiers)) {
      const explicit = Object.hasOwn(rules, name);
      entries.push({
        name,
        provider,
        explicit,
        info:
          sources[0]?.insights && Object.hasOwn(sources[0].insights, name)
            ? sources[0].insights[name]
            : undefined,
        quota: sources[0]?.quota,
        visible: visible.has(name),
        enabled: explicit
          ? rules[name]
          : !sources.some((s) => s.models?.[name] === "disabled"),
        defaults: sources
          .filter((s) => s.defaults?.includes(name))
          .map((s) => s.source.split("/")[1]),
      });
    }
  }

  return entries;
}
