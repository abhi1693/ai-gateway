"use client";
import { Summary as CostSummary } from "./costs/shared";
import { visit, replacePage } from "@/lib/navigation";
import { useState } from "react";
import { RouteSections } from "./route-report";
import { imageSummary } from "./image-features";
import { ImageOptions } from "./media/image-options";
import { OpenPlayground } from "./playground/links";
import type { ImageSettings } from "./media/attachments";
import {
  Budgets,
  Checks,
  controls,
  Effort,
  Escalation,
  EvaluationModel,
  Features,
  Steps,
} from "./route-controls";
import { Button, Input, Label, Link, Select, Textarea } from "@/ui/atoms";
import { CopyField, SearchField } from "@/ui/molecules/fields";
import {
  useCreateRoute,
  useUpdateRoute,
  useDeleteRoute,
  useSimulateRoute,
  useListModels,
  type Route,
  type RouteStrategy,
  type Weights,
} from "@/lib/api/generated";
import {
  Confirm,
  Edit,
  Facts,
  Missing,
  Table,
  recordId,
  type View,
} from "./resources";
import { Workspace, Panel, type Context } from "./workspace";

const strategies: Record<RouteStrategy, string> = {
  balanced: "Balanced",
  ordered: "Ordered policy",
  strict: "Strict order",
  canary: "Controlled rollout",
  intent: "Intent",
  lowest_cost: "Lowest cost",
  fastest: "Fastest",
  highest_quality: "Highest quality",
  highest_throughput: "Highest throughput",
  custom: "Custom",
};
const balanced: Weights = {
  quality: 30,
  cost: 25,
  latency: 20,
  reliability: 15,
  throughput: 10,
};
const limits = {
  max_cost_usd: "Max estimated cost (USD)",
  max_latency_ms: "Max mean latency (ms)",
  min_success_pct: "Min success rate (%)",
  min_context: "Min context (tokens)",
  min_quality: "Min intelligence index",
};
const limitKeys = Object.keys(limits) as (keyof typeof limits)[];
const href = (name: string) => "/routes/" + name;
const targets = (r: Route) => [
  ...(r.pools ?? []).map((p) => "pool/" + p),
  ...(r.connections ?? []),
];
function optional(form: FormData, key: string) {
  const value = form.get(key);
  return value ? Number(value) : null;
}

function ModelOrder({
  models,
  available,
  onChange,
}: {
  models: string[];
  available: string[];
  onChange: (models: string[]) => void;
}) {
  return (
    <div className="wide">
      {models.map((m, i) => (
        <div className="row" key={m}>
          <span>
            {i + 1}. {m}
            {!available.includes(m) ? " · unavailable" : ""}
          </span>
          <div className="actions">
            <Button
              type="button"
              disabled={!i}
              onClick={() => {
                const next = [...models];
                [next[i - 1], next[i]] = [m, next[i - 1]];
                onChange(next);
              }}
            >
              Move up
            </Button>
            <Button
              type="button"
              onClick={() => onChange(models.filter((n) => n !== m))}
            >
              Remove
            </Button>
          </div>
        </div>
      ))}
      <Label>
        Add model in priority order
        <Select
          value=""
          onChange={(e) => {
            if (e.target.value) onChange([...models, e.target.value]);
          }}
        >
          <option value="">Choose a model</option>
          {available
            .filter((m) => !models.includes(m))
            .sort()
            .map((m) => (
              <option value={m} key={m}>
                {m}
              </option>
            ))}
        </Select>
      </Label>
    </div>
  );
}
function Editor({
  ctx,
  name,
  current,
}: {
  ctx: Context;
  name: string;
  current?: Route;
}) {
  const { data, busy, options, run } = ctx;
  const create = useCreateRoute({ request: options }),
    update = useUpdateRoute({ request: options });
  const catalog = useListModels();
  const [strategy, setStrategy] = useState<RouteStrategy>(
    current?.strategy ?? "balanced",
  );
  const [weights, setWeights] = useState(current?.weights ?? balanced);
  const [chosen, setChosen] = useState(current ? targets(current) : []);
  const [selected, setSelected] = useState(current?.models ?? []);
  const [restrict, setRestrict] = useState(selected.length > 0);
  const [search, setSearch] = useState("");
  const connections = [
    ...data.subscriptions,
    ...data.managed_accounts,
    ...Object.keys(data.providers).filter(
      (n) => data.providers[n].provider_id !== "typesafe",
    ),
  ];
  const [judge, setJudge] = useState(current?.decision?.connection ?? "");
  const [model, setModel] = useState(current?.decision?.model ?? "");
  const judgeModels = Object.entries(
    catalog.data?.find((c) => c.source.split("/")[1] === judge)?.models ?? {},
  )
    .filter(([, status]) => status !== "disabled" && status !== "hidden")
    .map(([m]) => m)
    .sort();
  const groups = Object.entries(data.pools)
    .filter(([, members]) => members.every((n) => connections.includes(n)))
    .map(([n]) => "pool/" + n);
  const members = chosen.flatMap((n) =>
    n.startsWith("pool/") ? data.pools[n.slice(5)] : [n],
  );
  const available = new Set(
    (catalog.data ?? [])
      .filter((c) => members.includes(c.source.split("/")[1]))
      .flatMap((c) =>
        Object.entries(c.models ?? {})
          .filter(([, status]) => status !== "hidden" && status !== "disabled")
          .map(([id]) => id),
      ),
  );
  const performance =
    strategy === "fastest" || strategy === "highest_throughput";
  const fallbackOptions = new Set(
    restrict
      ? selected
      : [
          ...available,
          ...(current?.fallback_model ? [current.fallback_model] : []),
        ],
  );
  const [rules, setRules] = useState(Object.entries(current?.task_rules ?? {}));
  const [verify, setVerify] = useState(!!current?.validate_output);
  const [requireJson, setRequireJson] = useState(
    current?.structured_output === "require",
  );
  const [searchRequired, setSearchRequired] = useState(
    !!current?.require_search,
  );
  const rollout = strategy === "canary";
  const ordered = strategy === "ordered" || strategy === "strict" || rollout;
  const [steps, setSteps] = useState(
    current?.steps?.length
      ? current.steps
      : selected.map((model) => ({ model, reasoning_effort: null })),
  );
  const [schema, setSchema] = useState(
    current?.output_schema
      ? JSON.stringify(current.output_schema, null, 2)
      : "",
  );
  const [checks, setChecks] = useState(current?.checks ?? []);
  const [review, setReview] = useState(!!current?.evaluator);
  const [localError, setLocalError] = useState("");
  const orderedModels = [...new Set(steps.map((s) => s.model))];
  const allowedModels = ordered
    ? orderedModels
    : restrict
      ? selected
      : [...available];
  const [routeEffort, setRouteEffort] = useState(
    current?.reasoning_effort ?? "",
  );
  const duplicate =
    ordered &&
    new Set(
      steps.map((s) =>
        JSON.stringify([s.model, s.reasoning_effort || routeEffort]),
      ),
    ).size !== steps.length;
  const total = Object.values(weights).reduce((a, b) => a + b, 0);
  function toggle(list: string[], v: string) {
    return list.includes(v) ? list.filter((k) => k !== v) : [...list, v];
  }
  if (!connections.length)
    return (
      <Panel title="No chat provider accounts">
        <Link href="/providers/connections/add">Add a provider account</Link> to
        create your first route.
      </Panel>
    );
  return (
    <section className="panel route-config">
      {current && <h2>{"route/" + name}</h2>}
      <form
        className="route-editor route-policy"
        onChange={(e) => {
          if (
            e.target instanceof HTMLSelectElement &&
            e.target.name === "reasoning_effort"
          )
            setRouteEffort(e.target.value);
          if (
            e.target instanceof HTMLSelectElement &&
            e.target.name === "structured_output"
          )
            setRequireJson(e.target.value === "require");
        }}
        onSubmit={(e) => {
          e.preventDefault();
          const form = new FormData(e.currentTarget);
          const id = current ? name : String(form.get("name"));
          let extra: Partial<Route>;
          try {
            extra = controls(form, checks, review, schema);
            setLocalError("");
          } catch {
            setLocalError(
              "Enter a JSON object for the schema and a JSON string, number, boolean or null for each comparison value.",
            );
            return;
          }
          const route: Route = {
            ...extra,
            strategy,
            decision:
              strategy === "intent" ? { connection: judge, model } : null,
            connections: chosen.filter((n) => !n.includes("/")),
            pools: chosen
              .filter((n) => n.startsWith("pool/"))
              .map((n) => n.slice(5)),
            models: ordered ? orderedModels : restrict ? selected : [],
            steps: ordered ? steps : [],
            trial_percent: rollout ? Number(form.get("trial_percent")) : 0,
            validate_output: verify,
            require_search: searchRequired,
            decision_cache_seconds:
              strategy === "intent" ? Number(form.get("cache")) : 0,
            task_rules: Object.fromEntries(rules),
            routine_tiebreak:
              String(form.get("routine_tiebreak") || "") || null,
            fallback_model: String(form.get("fallback") || "") || null,
            prefer_subscriptions: form.has("prefer"),
            weights: strategy === "custom" ? weights : null,
          };
          for (const k of limitKeys) route[k] = optional(form, k);
          void run(async () => {
            await (current ? update : create).mutateAsync({
              name: id,
              data: { route, revision: data.revision },
            });
            visit(href(id));
          }, "Route saved.");
        }}
      >
        <div className="route-fields">
          {!current && (
            <Label>
              Route name
              <Input
                required
                name="name"
                pattern="(?!add$)[a-zA-Z0-9_\-]+"
                maxLength={48}
                placeholder="balanced"
              />
            </Label>
          )}
          <Label>
            Strategy
            <Select
              value={strategy}
              onChange={(e) => {
                const next = e.target.value as RouteStrategy;
                if (
                  !ordered &&
                  restrict &&
                  ["strict", "ordered", "canary"].includes(next)
                )
                  setSteps(
                    selected.map((model) => ({
                      model,
                      reasoning_effort: null,
                    })),
                  );
                setStrategy(next);
              }}
            >
              {Object.entries(strategies).map(([k, label]) => (
                <option value={k} key={k}>
                  {label}
                </option>
              ))}
            </Select>
          </Label>
          <Label className="wide">
            Description
            <Input
              name="description"
              placeholder="What should this route do?"
              maxLength={512}
              defaultValue={current?.description ?? ""}
            />
          </Label>
          {strategy === "intent" && (
            <>
              <Label>
                Decision provider account
                <Select
                  required
                  value={judge}
                  onChange={(e) => {
                    setJudge(e.target.value);
                    setModel("");
                  }}
                >
                  <option value="">Choose a provider account</option>
                  {[
                    ...data.subscriptions,
                    ...data.managed_accounts,
                    ...Object.keys(data.providers),
                  ].map((n) => (
                    <option key={n} value={n}>
                      {n}
                      {data.providers[n]?.provider_id === "typesafe"
                        ? " · TypeSafe"
                        : ""}
                    </option>
                  ))}
                </Select>
              </Label>
              <Label>
                Decision model
                <Select
                  required
                  value={model}
                  disabled={!judge || catalog.isLoading}
                  onChange={(e) => setModel(e.target.value)}
                >
                  <option value="">
                    {judge && !catalog.isLoading && !judgeModels.length
                      ? "No enabled models"
                      : "Choose a model"}
                  </option>
                  {judgeModels.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </Select>
              </Label>
              <small className="wide">
                The classifier receives the routing task or the latest user
                message. This extra call uses the caller’s token and budget.
                Only the provider accounts and pools below can answer.
              </small>
              <Label className="wide check">
                <Input
                  type="checkbox"
                  name="task_only"
                  defaultChecked={current?.task_only}
                />
                Require a task ID or routing task so messages stay out of
                classification
              </Label>
            </>
          )}
          {strategy === "custom" && (
            <>
              <h3 className="wide">Weights · {total} / 100</h3>
              {(Object.keys(weights) as (keyof Weights)[]).map((k) => (
                <Label key={k}>
                  {k[0].toUpperCase() + k.slice(1)} (%)
                  <Input
                    type="number"
                    min={0}
                    max={100}
                    required
                    value={weights[k]}
                    onChange={(e) =>
                      setWeights({ ...weights, [k]: Number(e.target.value) })
                    }
                  />
                </Label>
              ))}
            </>
          )}
          <small className="wide">
            {strategy === "balanced"
              ? "Quality 30%, cost 25%, latency 20%, reliability 15% and throughput 10%. "
              : ""}
            {rollout
              ? "Put the control first and the candidate second. Further steps are shared fallbacks. Only the selected path runs."
              : strategy === "strict"
                ? "Starts at the first step and stops if it is unavailable. Only a failed check can advance to the next step."
                : ordered
                  ? "Tries the first eligible model in your list. Only failed validation can trigger another answer."
                  : strategy === "intent"
                    ? "A task wins if it leads by at least 20 percentage points or is the sole leader at 70% or higher. Other results use Balanced."
                    : strategy === "balanced" || strategy === "custom"
                      ? "Missing metrics earn zero points."
                      : "Models without the required metric are excluded."}
          </small>
          <h3 className="wide">Provider accounts and pools</h3>
          <div className="wide token-grid">
            {[...groups, ...connections].map((v) => (
              <Label className="check" key={v}>
                <Input
                  type="checkbox"
                  checked={chosen.includes(v)}
                  onChange={() => setChosen(toggle(chosen, v))}
                />
                {v}
              </Label>
            ))}
          </div>
          <small className="wide">
            Select at least one target. A direct provider account uses its own
            permissions even when it belongs to a pool.
          </small>
          <Label className="wide check">
            <Input
              type="checkbox"
              name="prefer"
              defaultChecked={current?.prefer_subscriptions}
            />
            Prefer eligible subscriptions before comparing scores
          </Label>
          {ordered ? (
            <>
              <Steps
                steps={steps}
                available={[...available]}
                catalog={(catalog.data ?? []).filter((c) =>
                  members.includes(c.source.split("/")[1]),
                )}
                change={(s) => {
                  setSteps(s);
                  setSelected([...new Set(s.map((step) => step.model))]);
                }}
              />
              {rollout && (
                <>
                  <Label>
                    Candidate traffic (%)
                    <Input
                      name="trial_percent"
                      type="number"
                      required
                      min={0}
                      max={50}
                      defaultValue={current?.trial_percent ?? 0}
                    />
                  </Label>
                  <small>
                    Zero pauses the candidate. Identical messages and task use
                    the same split for this token and policy. Lower acceptance
                    across two groups of 20 results can pause candidate traffic.
                    Promotion is manual.
                  </small>
                  {steps.length < 2 && (
                    <small className="wide">
                      Add a control and a candidate to continue.
                    </small>
                  )}
                  {!!rules.length && (
                    <small role="alert">
                      Remove task rules to start a controlled rollout.
                    </small>
                  )}
                </>
              )}
              {duplicate && (
                <small role="alert">
                  Each step needs a unique model and effort.
                </small>
              )}
            </>
          ) : (
            <Label className="wide check">
              <Input
                type="checkbox"
                checked={restrict}
                onChange={(e) => setRestrict(e.target.checked)}
              />
              Limit this route to selected models
            </Label>
          )}
          {!ordered && restrict && (
            <>
              <div className="wide">
                <SearchField
                  label="Filter models"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />{" "}
                <small>
                  {selected.length} selected · {available.size} discovered
                </small>
              </div>
              <div className="wide token-grid">
                {Array.from(new Set([...selected, ...available]))
                  .sort()
                  .filter((m) => m.toLowerCase().includes(search.toLowerCase()))
                  .map((m) => (
                    <Label className="check" key={m}>
                      <Input
                        type="checkbox"
                        checked={selected.includes(m)}
                        onChange={() => setSelected(toggle(selected, m))}
                      />
                      {m}
                      {!available.has(m) && " · unavailable"}
                    </Label>
                  ))}
              </div>
            </>
          )}
          {strategy === "intent" && (
            <Label className="wide">
              Preferred model for tied routine tasks
              <Select
                name="routine_tiebreak"
                key={String(catalog.isLoading)}
                defaultValue={current?.routine_tiebreak ?? ""}
              >
                <option value="">Use standard tie order</option>
                {[
                  ...new Set(
                    restrict
                      ? selected
                      : [
                          ...available,
                          ...(current?.routine_tiebreak
                            ? [current.routine_tiebreak]
                            : []),
                        ],
                  ),
                ]
                  .sort()
                  .map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
              </Select>
              <small>
                Applies only when eligible models tie on routine tasks such as
                drafting an email.
              </small>
            </Label>
          )}
          {performance && (
            <>
              <Label className="wide">
                Fallback when no eligible model has measurements
                <Select
                  name="fallback"
                  defaultValue={current?.fallback_model ?? ""}
                  key={String(catalog.isLoading)}
                >
                  <option value="">None · require 24h measurements</option>
                  {[...fallbackOptions].sort().map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </Select>
              </Label>
              <small className="wide">
                The fallback still needs to pass every limit. Once a qualifying
                model has measurements, the route uses measured performance.
              </small>
            </>
          )}
        </div>
        <div className="route-options">
          <details open>
            <summary>Features</summary>
            <div className="route-fields">
              <Features route={current} />
            </div>
          </details>
          {(!rollout || rules.length > 0) && (
            <details open={strategy === "intent" || rules.length > 0}>
              <summary>
                Task rules{rules.length ? " · " + rules.length : ""}
              </summary>
              <div className="route-fields">
                {strategy === "intent" && (
                  <>
                    <Label>
                      Cache decisions (seconds)
                      <Input
                        type="number"
                        name="cache"
                        min={0}
                        max={86400}
                        defaultValue={current?.decision_cache_seconds ?? 0}
                        required
                      />
                    </Label>
                    <small>
                      Zero disables caching. Only identical routing tasks can
                      reuse a classification. Answers are always generated.
                    </small>
                  </>
                )}
                {rules.map(([task, order], i) => (
                  <div key={i} className="wide">
                    <Label>
                      Exact task ID or routing task
                      <Input
                        maxLength={2048}
                        value={task}
                        required
                        onChange={(e) =>
                          setRules(
                            rules.map((r, n) =>
                              i === n ? [e.target.value, order] : r,
                            ),
                          )
                        }
                      />
                    </Label>
                    <ModelOrder
                      models={order}
                      available={allowedModels}
                      onChange={(v) =>
                        setRules(rules.map((r, n) => (i === n ? [task, v] : r)))
                      }
                    />
                    <Button
                      type="button"
                      onClick={() => setRules(rules.filter((_, n) => n !== i))}
                    >
                      Remove task rule
                    </Button>
                  </div>
                ))}
                <div className="wide actions">
                  <small>
                    Optional. A matching task_id uses its own model order and
                    skips classification.
                  </small>
                  <Button
                    disabled={rollout || rules.length >= 32}
                    type="button"
                    onClick={() => setRules([...rules, ["", []]])}
                  >
                    Add task rule
                  </Button>
                </div>
                {new Set(rules.map(([k]) => k)).size !== rules.length && (
                  <small role="alert">Each task must be unique.</small>
                )}
              </div>
            </details>
          )}
          <details
            open={
              !!(
                current?.validate_output ||
                current?.checks?.length ||
                current?.output_schema ||
                current?.evaluator ||
                current?.require_search
              )
            }
          >
            <summary>Answer validation</summary>
            <div className="route-fields">
              <Label className="check wide">
                <Input
                  type="checkbox"
                  checked={verify}
                  onChange={(e) => setVerify(e.target.checked)}
                />
                Check completion and structured output before delivery
              </Label>
              <Label className="check wide">
                <Input
                  type="checkbox"
                  checked={searchRequired}
                  onChange={(e) => setSearchRequired(e.target.checked)}
                />
                Require a completed web search (Codex only)
              </Label>
              <Label className="wide">
                Output schema (optional)
                <Textarea
                  className="json-input"
                  value={schema}
                  onChange={(e) => setSchema(e.target.value)}
                  rows={schema ? 8 : 2}
                  spellCheck={false}
                  placeholder='{"type":"object","required":["summary"]}'
                />
                <small>
                  The gateway checks every answer against this schema. The
                  client can still supply additional constraints.
                </small>
              </Label>
              {schema.trim() && (
                <Label className="check wide">
                  <Input
                    name="send_schema"
                    type="checkbox"
                    defaultChecked={current?.send_schema}
                  />
                  Also send this schema to the provider for generation
                </Label>
              )}
              <Checks items={checks} change={setChecks} />
              <EvaluationModel
                route={current}
                connections={connections}
                catalog={catalog.data ?? []}
                enabled={review}
                change={setReview}
              />
              <Escalation
                route={current}
                enabled={
                  verify ||
                  requireJson ||
                  searchRequired ||
                  !!schema.trim() ||
                  !!checks.length ||
                  review
                }
              />
            </div>
          </details>
          <details
            open={
              !!(
                current?.deadline_ms ||
                current?.max_output_tokens ||
                current?.max_total_tokens ||
                current?.max_calls ||
                current?.max_searches != null ||
                current?.max_tokens_per_call ||
                current?.max_web_operations != null ||
                current?.concurrency ||
                current?.quota_reserve_pct ||
                current?.strict_limits
              )
            }
          >
            <summary>Execution budgets</summary>
            <div className="route-fields">
              <Budgets route={current} />
            </div>
          </details>
          <details open={limitKeys.some((k) => current?.[k] != null)}>
            <summary>Candidate filters</summary>
            <div className="route-fields">
              {limitKeys.map((k) => (
                <Label key={k}>
                  {limits[k]}
                  <Input
                    name={k}
                    type="number"
                    placeholder="No limit"
                    min={k === "min_context" || k === "max_latency_ms" ? 1 : 0}
                    step={
                      k === "max_cost_usd" || k === "min_success_pct"
                        ? "any"
                        : 1
                    }
                    max={
                      k === "min_success_pct" || k === "min_quality"
                        ? 100
                        : undefined
                    }
                    defaultValue={current?.[k] ?? ""}
                  />
                </Label>
              ))}
              <small className="wide">
                Limits require known values. Latency and success use local
                24-hour averages. Prices use base rates and the output budget.
                Provider fees may differ.
              </small>
            </div>
          </details>
        </div>
        {localError && (
          <p className="wide" role="alert">
            {localError}
          </p>
        )}
        <div className="wide actions save-bar">
          <Link variant="secondary" href={current ? href(name) : "/routes"}>
            Cancel
          </Link>
          <Button
            variant="primary"
            disabled={
              busy ||
              !chosen.length ||
              (strategy === "intent" &&
                (!judge || !judgeModels.includes(model))) ||
              (ordered ? !steps.length : restrict && !selected.length) ||
              duplicate ||
              (rollout && (steps.length < 2 || !!rules.length)) ||
              new Set(rules.map(([k]) => k)).size !== rules.length ||
              rules.some(
                ([task, order]) =>
                  !task.trim() ||
                  !order.length ||
                  order.length > 32 ||
                  ((restrict || ordered) &&
                    order.some((m) => !allowedModels.includes(m))),
              ) ||
              (strategy === "custom" && total !== 100)
            }
          >
            Save route
          </Button>
        </div>
      </form>
    </section>
  );
}
function Simulator({ ctx, name }: { ctx: Context; name: string }) {
  const sim = useSimulateRoute({ request: ctx.options });
  const route = ctx.data.routes?.[name];
  const decision = route?.decision;
  const [task, setTask] = useState("");
  const [taskId, setTaskId] = useState("");
  const [image, setImage] = useState(false);
  const [source, setSource] = useState(false);
  const [mask, setMask] = useState(false);
  const [options, setOptions] = useState<ImageSettings>({});
  const catalog = useListModels(undefined, {
    query: { enabled: image, refetchOnWindowFocus: false },
  });
  const members = new Set(
    route
      ? targets(route).flatMap((target) =>
          target.startsWith("pool/")
            ? ctx.data.pools[target.slice(5)]
            : [target],
        )
      : [],
  );
  const imageModels = image
    ? (catalog.data ?? [])
        .filter((item) => members.has(item.source.split("/")[1]))
        .flatMap((item) =>
          Object.entries(item.insights ?? {}).flatMap(([model, info]) =>
            (!route?.models?.length || route.models.includes(model)) &&
            info.image_profile &&
            item.models?.[model] !== "disabled"
              ? [info.image_profile]
              : [],
          ),
        )
    : [];
  const decisionKey =
    decision &&
    (Object.hasOwn(ctx.data.providers, decision.connection)
      ? "provider/"
      : "codex/") + decision.connection;
  const tokenOptions = ctx.data.tokens.map(({ id, name, policy }) => {
    const unavailable =
      decision &&
      (policy.paused ||
        (policy.expires && policy.expires * 1000 <= Date.now()) ||
        (policy.connections && !policy.connections.includes(decisionKey!)) ||
        (policy.models && !policy.models.includes(decision.model)));
    return (
      <option key={id} value={id} disabled={!!unavailable}>
        {name}
        {unavailable ? " · No decision access" : ""}
      </option>
    );
  });
  const winner = sim.data?.find((c) => c.status === "selected");
  const skipped = sim.variables?.data.unavailable_models ?? [];
  const excluded = new Map<string, number>();
  for (const c of sim.data ?? []) {
    if (c.status === "excluded" && c.reason)
      excluded.set(c.reason, (excluded.get(c.reason) ?? 0) + 1);
  }
  const assessment = winner?.assessment;
  const weights =
    assessment?.weights ??
    route?.weights ??
    (route?.strategy === "balanced" ? balanced : null);
  const missing =
    weights && winner
      ? Object.entries(weights).filter(
          ([k, w]) => w && winner.metrics?.[k] == null,
        )
      : [];
  function rerun(models: string[]) {
    if (sim.variables)
      sim.mutate({
        name,
        data: { ...sim.variables.data, unavailable_models: models },
      });
  }
  return (
    <Panel title="Simulate a request">
      <p>
        {route?.decision ? (
          <>
            Exact task rules skip classification. Otherwise each simulation,
            including reruns, sends the routing task or, when blank, the test
            prompt to {route.decision.connection} / {route.decision.model} using
            the selected token. Decision usage is billed. The answer model is
            never called.
          </>
        ) : (
          "Uses saved inventory and token grants. No inference or credits are used."
        )}{" "}
        Availability can change at dispatch. Leave the output limit blank to
        include Codex.
      </p>
      <form
        onChange={() => {
          if (!sim.isPending) sim.reset();
        }}
        onSubmit={(e) => {
          e.preventDefault();
          const form = new FormData(e.currentTarget);
          sim.mutate({
            name,
            data: {
              revision: ctx.data.revision,
              token_id: String(form.get("token")) || null,
              simulate_candidate: form.has("simulate_candidate"),
              task_id: taskId.trim() || null,
              routing_task: decision ? task.trim() || null : null,
              prompt:
                decision && !task.trim() ? String(form.get("prompt")) : null,
              input_tokens: Number(form.get("input")),
              output_tokens: optional(form, "output"),
              streaming: form.has("stream"),
              web_search: form.has("search"),
              structured: form.has("structured"),
              image: image
                ? {
                    ...options,
                    source,
                    mask,
                    preserve_unmasked: form.has("preserve_unmasked"),
                    references: Number(form.get("references")),
                  }
                : null,
              reasoning_effort: String(form.get("effort")) || null,
            },
          });
        }}
      >
        <Label className="wide">
          Access
          <Select name="token" required={!!route?.decision}>
            <option value="">
              {route?.decision ? "Choose an API token" : "Workspace"}
            </option>
            {tokenOptions}
          </Select>
        </Label>
        {route?.strategy === "canary" && (
          <Label className="wide check">
            <Input type="checkbox" name="simulate_candidate" />
            Simulate the candidate path regardless of traffic percentage
          </Label>
        )}
        <Label className="wide">
          Task ID (optional)
          <Input
            value={taskId}
            maxLength={96}
            pattern="[A-Za-z0-9_.\\-]+"
            onChange={(e) => setTaskId(e.target.value)}
            placeholder="summarize"
          />
        </Label>
        {decision && (
          <>
            <Label className="wide">
              Routing task (optional)
              <Input
                value={task}
                maxLength={2048}
                onChange={(e) => setTask(e.target.value)}
                placeholder="Extract product details from JSON evidence"
              />
            </Label>
            <Label className="wide">
              Test prompt
              <Textarea
                disabled={!!task.trim() || !!taskId.trim() || route?.task_only}
                required={!task.trim() && !taskId.trim()}
                name="prompt"
                rows={3}
                maxLength={16000}
                placeholder={
                  task.trim()
                    ? "Only the routing task will be sent"
                    : "Describe the task to classify"
                }
              />
            </Label>
          </>
        )}
        <Label>
          Estimated input tokens
          <Input
            type="number"
            min={1}
            max={10000000}
            required
            name="input"
            defaultValue={256}
          />
        </Label>
        <Label>
          Explicit output limit
          <Input
            type="number"
            min={1}
            max={131072}
            name="output"
            placeholder="Default · Codex compatible"
          />
        </Label>
        <Effort name="effort" />
        {Object.entries({
          stream: "Streaming",
          search: "Web search",
          structured: "Structured output",
        }).map(([k, v]) => (
          <Label className="check" key={k}>
            <Input
              name={k}
              type="checkbox"
              disabled={image && (k === "stream" || k === "structured")}
            />
            {v}
          </Label>
        ))}
        <Label className="check wide">
          <Input
            type="checkbox"
            checked={image}
            onChange={(event) => setImage(event.target.checked)}
          />
          Simulate image output
        </Label>
        {image && (
          <>
            <small className="wide">
              Test the required image capabilities without sending files. Upload
              the images in Playground.
            </small>
            <Label className="check">
              <Input
                type="checkbox"
                checked={source}
                onChange={(event) => {
                  setSource(event.target.checked);
                  if (!event.target.checked) setMask(false);
                }}
              />
              Edit a source image
            </Label>
            <Label className="check">
              <Input
                type="checkbox"
                checked={mask}
                disabled={!source}
                onChange={(event) => setMask(event.target.checked)}
              />
              Use an edit mask
            </Label>
            <Label>
              Reference images
              <Input
                type="number"
                name="references"
                min="0"
                max={6 - Number(source) - Number(mask)}
                required
                defaultValue="0"
              />
            </Label>
            <ImageOptions
              variants={imageModels}
              value={options}
              onChange={setOptions}
              disabled={sim.isPending}
            />
            {mask && (
              <>
                <Label className="check">
                  <Input
                    key={options.size}
                    name="preserve_unmasked"
                    type="checkbox"
                    disabled={
                      !options.size ||
                      !imageModels.some(
                        (v) =>
                          v.image_preserve_unmasked &&
                          v.image_sizes.includes(options.size!),
                      )
                    }
                  />
                  Keep unmasked pixels unchanged
                </Label>
                <small>
                  Select the source size to simulate pixel protection. Jobs
                  verifies the source and mask when you upload them.
                </small>
              </>
            )}
            {catalog.isError && (
              <small className="wide" role="alert">
                Refresh Models to check available image sizes and quality.
              </small>
            )}
          </>
        )}
        <div className="actions wide">
          <Button
            variant="primary"
            disabled={sim.isPending || (image && catalog.isLoading)}
          >
            {route?.decision ? "Run decision" : "Simulate"}
          </Button>
        </div>
      </form>
      {sim.isError && (
        <p role="alert">
          {new Map([
            [
              "token_rate_limit",
              "The token has reached its request rate limit.",
            ],
            ["image_generation_disabled", "This route blocks image output."],
            [
              "image_editing_disabled",
              "This route blocks source image editing.",
            ],
            [
              "image_references_disabled",
              "This route blocks reference images.",
            ],
            ["image_mask_disabled", "This route blocks edit masks."],
            ["token_budget_exhausted", "The token has no remaining budget."],
            [
              "token_budget_pending",
              "Another request is using this token’s budget. Try again after it finishes.",
            ],
            [
              "invalid_decision_response",
              "The classifier returned invalid probabilities. Try another decision model.",
            ],
            [
              "decision_model_unavailable",
              "The selected decision model is unavailable. Check the provider account and model permissions.",
            ],
          ]).get(sim.error instanceof Error ? sim.error.message : "") ??
            (route?.decision
              ? "Decision failed. Check token access, output budget and workspace revision."
              : "Simulation failed. Check token access, output budget and workspace revision.")}
        </p>
      )}
      {sim.data && (
        <>
          <h3>
            {sim.data[0]?.status === "selected"
              ? "Selected " + sim.data[0].connection + " / " + sim.data[0].model
              : "No eligible model"}
          </h3>
          {image && winner && sim.variables?.data.image && (
            <OpenPlayground
              target={"route/" + name}
              image={sim.variables.data.image}
            >
              Create image with this route
            </OpenPlayground>
          )}
          {assessment && (
            <Facts
              items={[
                ["Decision model", assessment.model],
                [
                  "Decision tokens",
                  assessment.usage?.total_tokens ?? "Unreported",
                ],
                ["Routing profile", assessment.task],
                ["Profile selection", assessment.explanation],
                [
                  "Top confidence",
                  Math.round(100 * assessment.confidence) + "%",
                ],
                [
                  "Task probabilities",
                  Object.entries(assessment.probabilities)
                    .map(([k, v]) => k + " " + Math.round(100 * v) + "%")
                    .join(" · "),
                ],
                [
                  "Applied weights",
                  Object.entries(assessment.weights)
                    .map(([k, v]) => k + " " + v + "%")
                    .join(" · "),
                ],
              ]}
            />
          )}
          {winner && (
            <p>
              {strategies[route?.strategy ?? "balanced"]} ·{" "}
              {winner.score == null
                ? winner.reason
                : winner.score.toFixed(2) + " / 100 points"}
              {weights?.quality !== 0 &&
                winner.metrics?.quality != null &&
                " · Quality index " + winner.metrics.quality}
              {route?.prefer_subscriptions &&
                winner.subscription &&
                " · Subscription preferred"}
            </p>
          )}
          {missing.length > 0 && (
            <p>
              {missing.reduce((n, [, w]) => n + w, 0)} points unavailable for
              this model. Missing {missing.map(([k]) => k).join(", ")}.
            </p>
          )}
          {excluded.size > 0 && (
            <p>
              {[...excluded]
                .sort((a, b) => b[1] - a[1])
                .map(([reason, count]) => count + " × " + reason)
                .join(" · ")}
            </p>
          )}
          {!winner && excluded.has("Unsupported reasoning effort") && (
            <p>
              Choose Model default or a supported level from the model details.
            </p>
          )}
          {!winner &&
            (excluded.has("Latency unknown or stale") ||
              excluded.has("Throughput unknown or stale")) && (
              <p>
                No eligible model has the required local measurements from the
                last 24 hours.{" "}
                {route?.fallback_model ? (
                  "The fallback is also unavailable."
                ) : (
                  <>
                    {" "}
                    <Link href={href(name) + "/edit"}>
                      Choose a fallback model
                    </Link>{" "}
                    or send a request directly to a candidate to collect
                    measurements.
                  </>
                )}
              </p>
            )}
          {skipped.length > 0 && (
            <p>
              Simulated unavailable across all provider accounts ·{" "}
              {skipped.join(", ")}
            </p>
          )}
          <div className="actions">
            {winner && skipped.length < 512 && (
              <Button
                type="button"
                onClick={() => rerun([...skipped, winner.model])}
              >
                Simulate without {winner.model}
              </Button>
            )}
            {skipped.length > 0 && (
              <Button type="button" onClick={() => rerun([])}>
                {decision ? "Rerun with all models" : "Restore all models"}
              </Button>
            )}
          </div>
          <Table
            label="candidates"
            rows={sim.data}
            empty="No candidates."
            columns={[
              {
                label: "Candidate",
                value: (c) =>
                  [c.model, c.connection, c.target, c.reason].join(" "),
                render: (c) => (
                  <>
                    {c.model || "—"}
                    {c.reasoning_effort ? " · " + c.reasoning_effort : ""}
                    <small>
                      {c.connection}
                      {c.target.startsWith("pool/") ? " · " + c.target : ""}
                    </small>
                    <small>{c.reason}</small>
                    {c.metrics &&
                      Object.keys(c.metrics).some((k) => k !== "cost") && (
                        <small>
                          {Object.entries(c.metrics)
                            .filter(([k]) => k !== "cost")
                            .map(([k, v]) =>
                              k === "capability_match"
                                ? "Confirmed capability match"
                                : k +
                                  " " +
                                  Number(v.toFixed(2)) +
                                  ({
                                    latency: " ms",
                                    reliability: "%",
                                    throughput: " tok/s",
                                    quality: "",
                                  }[k] ?? ""),
                            )
                            .join(" · ")}
                        </small>
                      )}
                  </>
                ),
              },
              {
                label: "Score",
                value: (c) => c.score ?? -1,
                render: (c) => c.score?.toFixed(2) ?? "—",
              },
              {
                label: "Estimated USD",
                render: (c) =>
                  c.subscription
                    ? "Subscription"
                    : (c.metrics?.cost?.toLocaleString("en-US", {
                        maximumFractionDigits: 9,
                      }) ?? "—"),
              },
              {
                label: "Decision",
                value: (c) => c.status ?? "",
                render: (c) => (
                  <span
                    className={c.status === "selected" ? "pill" : "pill off"}
                  >
                    {c.status}
                  </span>
                ),
              },
            ]}
          />
        </>
      )}
    </Panel>
  );
}
function Body({ ctx, view }: { ctx: Context; view: View }) {
  const { data, options, run, busy } = ctx;
  const del = useDeleteRoute({ request: options });
  const routes = data.routes ?? {};
  const name = recordId();
  const row = Object.hasOwn(routes, name) ? routes[name] : undefined;
  function actions(id: string, compact = false) {
    return (
      <div className="actions">
        {!compact && <OpenPlayground target={"route/" + id} />}
        <Edit href={href(id)} name={id} compact={compact} />
        <Confirm
          compact={compact}
          label="Delete"
          title={"Delete route " + id + "?"}
          busy={busy}
          action={() =>
            run(async () => {
              await del.mutateAsync({
                name: id,
                params: { revision: data.revision },
              });
              if (!compact) replacePage("/routes");
            }, "Route deleted.")
          }
        >
          Clients using route/{id} will stop working. Provider accounts and
          pools remain available.
        </Confirm>
      </div>
    );
  }
  if (view === "list")
    return (
      <Table
        label="routes"
        rows={Object.entries(routes)}
        add="Add route"
        href="/routes"
        empty="No routes yet. Add a route to compare models across provider accounts."
        columns={[
          {
            label: "Route",
            value: ([id]) => id,
            render: ([id, r]) => (
              <>
                <Link href={href(id)}>{id}</Link>
                {r.description && <small>{r.description}</small>}
              </>
            ),
          },
          {
            label: "Strategy",
            value: ([, r]) => strategies[r.strategy ?? "balanced"],
          },
          { label: "Targets", value: ([, r]) => targets(r).join(", ") },
          {
            label: "Models",
            value: ([, r]) => r.models?.length || "All eligible",
          },
          {
            label: "Actions",
            rowAction: true,
            render: ([id]) => actions(id, true),
          },
        ]}
      />
    );
  if (view !== "add" && !row) return <Missing href="/routes" />;
  if (view !== "detail" || !row)
    return <Editor ctx={ctx} name={name} current={row} />;
  return (
    <>
      <Panel title={name}>
        <div className="record-head">
          <CopyField label="Model ID" value={"route/" + name} />
          {actions(name)}
        </div>
        {row.description && <p>{row.description}</p>}
      </Panel>
      <CostSummary filters={{ route: name, group: "role" }} showTop />
      <RouteSections name={name} ctx={ctx}>
        <Facts
          items={[
            ["Strategy", strategies[row.strategy ?? "balanced"]],
            ...(row.strategy === "canary"
              ? [
                  [
                    "Candidate traffic",
                    (row.trial_percent ?? 0) +
                      "% · Step 1 is the control, step 2 is the candidate",
                  ] as [string, string],
                ]
              : []),
            ["Targets", targets(row).join(", ")],
            ...(row.routine_tiebreak
              ? [
                  ["Routine tie preference", row.routine_tiebreak] as [
                    string,
                    string,
                  ],
                ]
              : []),
            ...(row.decision
              ? [
                  [
                    "Decision model",
                    row.decision.connection + " / " + row.decision.model,
                  ] as [string, string],
                ]
              : []),
            ...(row.fallback_model
              ? [["Fallback", row.fallback_model] as [string, string]]
              : []),
            [
              "Models",
              row.steps
                ?.map(
                  (s) =>
                    s.model +
                    (s.reasoning_effort ? " (" + s.reasoning_effort + ")" : ""),
                )
                .join(" → ") ||
                row.models?.join(
                  row.strategy === "ordered" ||
                    row.strategy === "strict" ||
                    row.strategy === "canary"
                    ? " → "
                    : ", ",
                ) ||
                "All eligible",
            ],
            [
              "Validation",
              [
                row.validate_output ? "Check output" : "",
                row.require_search ? "Require search" : "",
                row.output_schema ? "Saved schema" : "",
                row.checks?.length ? row.checks.length + " field checks" : "",
                row.evaluator ? "Evaluator · " + row.evaluator.model : "",
              ]
                .filter(Boolean)
                .join(" · ") || "Off",
            ],
            ["Maximum answer attempts", row.max_attempts ?? 1],
            ["Route effort", row.reasoning_effort || "Model default"],
            [
              "Features",
              [
                row.streaming === false ? "No streaming" : "Streaming",
                "Web search · " + (row.web_search ?? "allow"),
                "Structured · " + (row.structured_output ?? "allow"),
              ].join(" / "),
            ],
            ["Image permissions", imageSummary(row)],
            [
              "Execution budgets",
              [
                row.deadline_ms && row.deadline_ms + " ms",
                row.max_calls && row.max_calls + " calls",
                row.max_tokens_per_call &&
                  row.max_tokens_per_call + " tokens per call",
                row.max_searches != null && row.max_searches + " searches",
                row.max_total_tokens &&
                  row.max_total_tokens + " reported tokens",
                row.max_output_tokens &&
                  row.max_output_tokens + " output tokens",
                row.max_web_operations != null &&
                  row.max_web_operations + " web operations",
                row.quota_reserve_pct && row.quota_reserve_pct + "% reserve",
                row.concurrency && row.concurrency + " in flight",
                row.strict_limits && "Strict limits",
              ]
                .filter(Boolean)
                .join(" · ") || "Project and token limits",
            ],
            ...(row.decision
              ? [
                  [
                    "Decision cache",
                    row.decision_cache_seconds
                      ? row.decision_cache_seconds + " seconds"
                      : "Off",
                  ] as [string, string],
                ]
              : []),
            ...Object.entries(row.task_rules ?? {}).map(
              ([k, v]) => [k, v.join(" → ")] as [string, string],
            ),
            [
              "Subscriptions",
              row.prefer_subscriptions ? "Prefer" : "Standard ranking",
            ],
            [
              "Weights",
              row.weights || row.strategy === "balanced"
                ? Object.entries(row.weights ?? balanced)
                    .map(([k, v]) => k + " " + v + "%")
                    .join(" · ")
                : row.decision
                  ? "Determined per request"
                  : row.strategy === "ordered" ||
                      row.strategy === "strict" ||
                      row.strategy === "canary"
                    ? "Model priority"
                    : "Single metric",
            ],
            ...limitKeys.map(
              (k) =>
                [limits[k], row[k] ?? "No limit"] as [string, string | number],
            ),
          ]}
        />
        <Simulator ctx={ctx} name={name} />
      </RouteSections>
    </>
  );
}
export function Routes({ view }: { view: View }) {
  return (
    <Workspace
      title="Routes"
      page={
        view === "list"
          ? undefined
          : view === "add"
            ? "Add route"
            : view === "edit"
              ? "Edit route"
              : "Route details"
      }
    >
      {(ctx) => <Body ctx={ctx} view={view} />}
    </Workspace>
  );
}
