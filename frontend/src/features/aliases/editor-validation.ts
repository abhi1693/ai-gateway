import { fieldText } from "@/lib/field-value";
import type {
  Alias,
  AliasTarget,
  Catalog,
  WorkspaceInfo,
} from "@/lib/api/generated";
import { buildAlias, type Rules } from "./controls";
import { canNest, enabledModels, role, targetKey } from "./graph";
import { balanced } from "./policy";
import { incomplete, rotation } from "./strategies";

export type EditorProblem = { field: string; message: string };

function problem(field: string, message: string): EditorProblem {
  return { field, message };
}

type Graph = WorkspaceInfo["aliases"];

function nameProblem(name: string, graph: Graph, editing: boolean) {
  if (!name.trim()) return problem("alias-name", "Enter an alias name.");
  if (!/^[a-zA-Z0-9_-]{1,48}$/.test(name))
    return problem(
      "alias-name",
      "Use letters, numbers, hyphens or underscores in the alias name.",
    );
  if (name === "add" || (!editing && Object.hasOwn(graph, name)))
    return problem(
      "alias-name",
      "Choose a different name. This one is already in use or reserved.",
    );
}

function countProblem({ strategy = "direct", targets, enabled }: Alias) {
  if (strategy === "direct" && targets.length !== 1)
    return problem(
      "alias-strategy",
      "Direct uses one target. Remove extra targets or choose another strategy.",
    );
  if (
    (rotation(strategy) || strategy === "canary" || strategy === "failover") &&
    targets.length < 2
  )
    return problem(
      "add-target",
      "Add a second target or choose another strategy.",
    );
  if (enabled !== false && targets.every((t) => t.enabled === false))
    return problem("enabled-0", "Enable at least one target for this alias.");
}

function targetProblem(
  { strategy = "direct", targets }: Alias,
  t: AliasTarget,
  i: number,
  graph: Graph,
  name: string,
) {
  const label = role(strategy, i);
  if (strategy === "canary" && i < 2 && t.enabled === false)
    return problem(
      "enabled-" + i,
      "Enable both the control and the candidate.",
    );
  if (!t.alias && !t.connection)
    return problem(
      "account-" + i,
      "Choose an account or alias" +
        (targets.length === 1 ? "." : " for " + label + "."),
    );
  if (
    t.alias &&
    (!Object.hasOwn(graph, t.alias) || !canNest(graph, t.alias, name))
  )
    return problem(
      "account-" + i,
      "Choose an available alias that does not reference this one.",
    );
  if (incomplete(strategy, t))
    return problem("model-" + i, "Choose a model for " + t.connection + ".");
}

function routingProblem(alias: Alias, graph: Graph, name: string) {
  const seen = new Set<string>();
  for (const [i, t] of alias.targets.entries()) {
    const issue = targetProblem(alias, t, i, graph, name);
    if (issue) return issue;
    const key = targetKey(t);
    if (seen.has(key))
      return problem(
        "account-" + i,
        role(alias.strategy, i) +
          " repeats another target. Choose a different account, model or effort.",
      );
    seen.add(key);
  }
}

function strategyProblem(
  alias: Alias,
  allowed: string[],
  decisionModels: string[],
) {
  const { strategy, decision } = alias;
  if (strategy === "intent") {
    if (!decision?.connection)
      return problem(
        "decision-account",
        "Choose an account to classify tasks.",
      );
    if (!decisionModels.includes(decision.model))
      return problem("decision-model", "Choose an available decision model.");
    if (alias.routine_tiebreak && !allowed.includes(alias.routine_tiebreak))
      return problem(
        "routine-tiebreak",
        "Choose an available model or use the standard tie order.",
      );
  }
  if (
    (strategy === "fastest" || strategy === "highest_throughput") &&
    alias.fallback_model &&
    !allowed.includes(alias.fallback_model)
  )
    return problem(
      "fallback-model",
      "Choose an available fallback model or clear the fallback.",
    );
  if (
    strategy === "custom" &&
    Object.values(alias.weights ?? balanced).reduce((a, b) => a + b, 0) !== 100
  )
    return problem("score-quality", "Adjust the score weights to total 100%.");
}

function ruleProblem(rules: Rules, models: string[], rollout: boolean) {
  if (rules.length && rollout)
    return problem(
      "remove-rule-0",
      "Remove task rules or choose a strategy other than controlled rollout.",
    );
  const tasks = new Set<string>();
  for (const [i, [task, order]] of rules.entries()) {
    if (!task.trim())
      return problem(
        "task-" + i,
        "Enter a task ID or remove rule " + (i + 1) + ".",
      );
    if (tasks.has(task))
      return problem("task-" + i, "Each task must be unique.");
    tasks.add(task);
    const stale = order.findIndex((m) => !models.includes(m));
    if (stale !== -1)
      return problem(
        "order-" + i + "-remove-" + stale,
        "Remove the unavailable model from rule " +
          (i + 1) +
          " or restore it in Routing.",
      );
    if (!order.length)
      return problem(
        models.length ? "order-" + i : "remove-rule-" + i,
        "Choose a model or remove rule " + (i + 1) + ".",
      );
  }
}

function responseProblem(
  alias: Alias,
  schema: string | null,
  catalog: Catalog[],
) {
  const effort = alias.targets.findIndex((t) => t.reasoning_effort);
  if (
    alias.allow_reasoning === false &&
    (alias.reasoning_effort || effort !== -1)
  )
    return problem(
      "allow-reasoning",
      "Allow reasoning or clear the selected reasoning effort.",
    );
  if (alias.reasoning_effort && effort !== -1)
    return problem(
      "effort-" + effort,
      "Set reasoning effort on the alias or on individual targets.",
    );
  if (
    alias.structured_output === "deny" &&
    (schema !== null || alias.checks?.length)
  )
    return problem(
      "structured-output",
      "Allow structured output or remove the JSON checks.",
    );
  return searchProblem(alias) ?? evaluatorProblem(alias, catalog);
}

function searchProblem(alias: Alias) {
  if (alias.require_search && alias.web_search === "deny")
    return problem(
      "web-search",
      "Allow web search or turn off the completed search requirement.",
    );
  if (alias.require_search || alias.web_search === "enable") {
    let key;
    if (alias.max_searches === 0) key = "max_searches";
    else if (alias.max_web_operations === 0) key = "max_web_operations";
    else key = null;
    if (key)
      return problem(
        key,
        "Raise or clear this zero limit to allow web search, or change Responses.",
      );
  }
}

function evaluatorProblem(alias: Alias, catalog: Catalog[]) {
  if (alias.evaluator) {
    const { connection, model, criteria } = alias.evaluator;
    if (!connection)
      return problem("review-account", "Choose an evaluator provider account.");
    if (!enabledModels(catalog, connection).includes(model))
      return problem("review-model", "Choose an available evaluator model.");
    if (!criteria.trim())
      return problem(
        "review-criteria",
        "Enter acceptance criteria for the review.",
      );
  }
}

function isSchema(
  value: unknown,
): value is NonNullable<Alias["output_schema"]> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function parseSchema(schema: string | null) {
  if (schema === null) return { output: null };
  try {
    const output: unknown = JSON.parse(schema);
    if (isSchema(output)) return { output };
    return problem("output-schema", "Use a JSON object for the output schema.");
  } catch {
    return problem(
      "output-schema",
      "Enter a valid JSON schema or remove the schema.",
    );
  }
}

function parseLiteral(values: FormData, field: string) {
  try {
    const value: unknown = JSON.parse(fieldText(values.get(field)));
    if (
      value === null ||
      typeof value === "boolean" ||
      (typeof value === "string" && value.length <= 256) ||
      (typeof value === "number" && Number.isFinite(value))
    )
      return { value };
    return problem(field, "Use a short JSON string, number, boolean or null.");
  } catch {
    return problem(
      field,
      "Enter a valid JSON value. Put text in double quotes.",
    );
  }
}

function parseChecks(items: Alias["checks"], values: FormData) {
  const checks: NonNullable<Alias["checks"]> = [];
  for (const [i, item] of (items ?? []).entries()) {
    if (item.operator === "equals" || item.operator === "contains") {
      const literal = parseLiteral(values, "literal-" + i);
      if ("field" in literal) return literal;
      checks.push({ ...item, value: literal.value });
    } else if (item.operator === "exists") {
      checks.push(item);
    } else {
      checks.push({ ...item, source: item.source ?? "" });
    }
  }
  return checks;
}

export function prepareAlias({
  alias,
  name,
  graph,
  editing,
  catalog,
  models,
  decisionModels,
  rules,
  schema,
  form,
  values,
}: {
  alias: Alias;
  name: string;
  graph: WorkspaceInfo["aliases"];
  editing: boolean;
  catalog: Catalog[];
  models: string[];
  decisionModels: string[];
  rules: Rules;
  schema: string | null;
  form: HTMLFormElement;
  values: FormData;
}): Alias | EditorProblem {
  const issue =
    nameProblem(name, graph, editing) ??
    countProblem(alias) ??
    routingProblem(alias, graph, name) ??
    strategyProblem(alias, models, decisionModels) ??
    responseProblem(alias, schema, catalog) ??
    ruleProblem(rules, models, alias.strategy === "canary");
  if (issue) return issue;
  const parsed = parseSchema(schema);
  if ("field" in parsed) return parsed;
  const checks = parseChecks(alias.checks, values);
  if (!Array.isArray(checks)) return checks;
  // A hidden panel may contain an invalid numeric field or an unavailable
  // combobox option. Reveal its panel before trying to focus it.
  const invalid = form.querySelector<HTMLInputElement>(
    "input:invalid, textarea:invalid",
  );
  if (invalid) return problem(invalid.id, invalid.validationMessage);
  return buildAlias(alias, rules, schema, parsed.output, checks);
}
