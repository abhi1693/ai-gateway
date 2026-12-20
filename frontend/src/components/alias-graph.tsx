import type {
  Alias,
  AliasTarget,
  Catalog,
  WorkspaceInfo,
} from "@/lib/api/generated";
import { Link } from "@/ui/atoms";

type Graph = WorkspaceInfo["aliases"];
type Pair = { connection: string; model?: string | null };

// Display the actual account/model pairs. A parent pin narrows a child and
// never turns two independently chosen targets into a cross product.
export function leaves(
  targets: AliasTarget[],
  graph: Graph,
  active = true,
): Pair[] {
  function expand(
    items: AliasTarget[],
    pin: string | null,
    depth: number,
  ): Pair[] {
    if (depth > 4) return [];
    return items.flatMap((t): Pair[] => {
      if (
        (active && t.enabled === false) ||
        (pin && t.model && pin !== t.model)
      )
        return [];
      const model = t.model || pin;
      if (t.connection) return [{ connection: t.connection, model }];
      if (!t.alias || !Object.hasOwn(graph, t.alias)) return [];
      const child = graph[t.alias];
      if (active && child.enabled === false) return [];
      return expand(child.targets, model, depth + 1);
    });
  }
  return expand(targets, null, 1);
}

export function modelsFor(
  items: AliasTarget[],
  graph: Graph,
  catalog: Catalog[],
) {
  const models = new Set<string>();
  for (const { connection, model } of leaves(items, graph, false)) {
    const source = catalog.find((c) => c.source.split("/")[1] === connection);
    for (const [id, state] of Object.entries(source?.models ?? {})) {
      if (
        (!model || id === model) &&
        state !== "hidden" &&
        state !== "disabled"
      )
        models.add(id);
    }
  }
  return [...models].sort();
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
      leaves(graph[name].targets, graph, false).some(
        (t) =>
          t.connection === account && (!model || !t.model || t.model === model),
      ),
    )
    .sort();
}

export function AliasLinks({ names }: { names: string[] }) {
  return names.length ? (
    <span className="alias-links">
      {names.map((name) => (
        <Link key={name} href={"/aliases/" + name}>
          {name}
        </Link>
      ))}
    </span>
  ) : (
    <>—</>
  );
}

export function aliasStatus(alias: Alias) {
  return alias.enabled === false
    ? "Disabled"
    : alias.published === false
      ? "Internal"
      : "Published";
}

export function targetLabel(t: AliasTarget) {
  return t.alias
    ? t.alias + (t.model ? " · " + t.model : "")
    : t.connection + "/" + (t.model || "*");
}

export function role(strategy: Alias["strategy"], index: number) {
  if (strategy === "failover") return index ? "Fallback " + index : "Primary";
  if (strategy === "canary")
    return ["Control", "Candidate"][index] ?? "Fallback " + (index - 1);
  if (strategy === "direct") return "Target";
  return "Target " + (index + 1);
}

export function share(items: AliasTarget[], t: AliasTarget) {
  const total = items.reduce(
    (sum, item) => (item.enabled === false ? sum : sum + (item.weight ?? 1)),
    0,
  );
  const percentage =
    t.enabled === false || !total ? 0 : (100 * (t.weight ?? 1)) / total;
  return percentage > 0 && percentage < 0.1
    ? "<0.1%"
    : +percentage.toFixed(1) + "%";
}
