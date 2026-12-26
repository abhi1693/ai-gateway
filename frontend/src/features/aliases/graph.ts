import { compareIdentifiers } from "@/lib/compare";
import type {
  Alias,
  AliasTarget,
  Catalog,
  WorkspaceInfo,
} from "@/lib/api/generated";

type Graph = WorkspaceInfo["aliases"];

type Pair = { connection: string; model?: string | null };

// Include disabled targets when editing or looking up references.
// A parent model pin narrows the choices on each nested branch.
function leaves(targets: AliasTarget[], graph: Graph): Pair[] {
  function expand(
    items: AliasTarget[],
    pin: string | null,
    depth: number,
  ): Pair[] {
    if (depth > 4) return [];
    return items.flatMap((t): Pair[] => {
      if (pin && t.model && pin !== t.model) return [];
      const model = t.model || pin;
      if (t.connection) return [{ connection: t.connection, model }];
      if (!t.alias || !Object.hasOwn(graph, t.alias)) return [];
      const child = graph[t.alias];
      return expand(child.targets, model, depth + 1);
    });
  }
  return expand(targets, null, 1);
}

export function enabledModels(catalog: Catalog[], connection: string) {
  const source = catalog.find((c) => c.source.split("/")[1] === connection);
  return Object.entries(source?.models ?? {})
    .filter(([, status]) => status !== "hidden" && status !== "disabled")
    .map(([id]) => id);
}

export function modelsFor(
  items: AliasTarget[],
  graph: Graph,
  catalog: Catalog[],
) {
  const models = new Set<string>();
  for (const { connection, model } of leaves(items, graph)) {
    for (const id of enabledModels(catalog, connection)) {
      if (!model || id === model) models.add(id);
    }
  }
  return [...models].sort(compareIdentifiers);
}

export function canNest(graph: Graph, name: string, parent: string) {
  function safe(name: string, depth: number): boolean {
    if (depth > 4 || name === parent || !Object.hasOwn(graph, name))
      return false;
    const child = graph[name];
    return child.targets.every((t) => !t.alias || safe(t.alias, depth + 1));
  }
  const child = graph[name];
  return (
    !child.decision &&
    !child.evaluator &&
    !Object.keys(child.task_rules ?? {}).length &&
    child.strategy !== "canary" &&
    safe(name, 2)
  );
}

export function references(graph: Graph, account: string, model?: string) {
  return Object.keys(graph)
    .filter((name) =>
      leaves(graph[name].targets, graph).some(
        (t) =>
          t.connection === account && (!model || !t.model || t.model === model),
      ),
    )
    .sort(compareIdentifiers);
}

export function aliasStatus(alias: Alias) {
  if (alias.enabled === false) return "Disabled";
  if (alias.published === false) return "Internal";
  return "Published";
}

// A saved route can repeat the same model only at a different effort.
export function targetKey(target: AliasTarget) {
  return JSON.stringify([
    target.connection,
    target.alias,
    target.model,
    target.reasoning_effort,
  ]);
}

export function targetLabel(t: AliasTarget) {
  if (!t.alias) return t.connection + "/" + (t.model || "*");
  return t.alias + (t.model ? " · " + t.model : "");
}

export function role(strategy: Alias["strategy"], index: number) {
  if (strategy === "failover") return index ? "Fallback " + index : "Primary";
  if (strategy === "canary")
    return ["Control", "Candidate"][index] ?? "Fallback " + (index - 1);
  if (strategy === "direct") return "Target";
  return "Target " + (index + 1);
}

export function share(items: AliasTarget[], t: AliasTarget, weighted = true) {
  const weight = (target: AliasTarget) => (weighted ? (target.weight ?? 1) : 1);
  const total = items.reduce(
    (sum, item) => (item.enabled === false ? sum : sum + weight(item)),
    0,
  );
  const percentage =
    t.enabled === false || !total ? 0 : (100 * weight(t)) / total;
  return percentage > 0 && percentage < 0.1
    ? "<0.1%"
    : +percentage.toFixed(1) + "%";
}
