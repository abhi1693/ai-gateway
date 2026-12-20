"use client";
import { Summary as CostSummary } from "./costs/shared";
import { visit, replacePage } from "@/lib/navigation";
import { useState, type ReactNode } from "react";
import { AliasSections } from "./alias-report";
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
} from "./alias-controls";
import { Button, Input, Label, Link, Select, Textarea } from "@/ui/atoms";
import { CopyField } from "@/ui/molecules/fields";
import {
  useCreateAlias,
  useUpdateAlias,
  useDeleteAlias,
  useSimulateAlias,
  useListModels,
  type Alias,
  type AliasTarget,
  type AliasStrategy,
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

import {
  aliasStatus,
  targetLabel,
  leaves,
  modelsFor,
  canNest,
  AliasLinks,
} from "./alias-graph";
import {
  TargetEditor,
  TargetList,
  StrategyPicker,
  strategyDescription,
  strategies,
  scored,
  incomplete,
  rotation,
} from "./alias-targets";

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
const href = (name: string) => "/aliases/" + name;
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
  current?: Alias;
}) {
  const { data, busy, options, run } = ctx;
  const create = useCreateAlias({ request: options }),
    update = useUpdateAlias({ request: options });
  const catalog = useListModels();
  const [strategy, setStrategy] = useState<AliasStrategy>(
    current?.strategy ?? "direct",
  );
  const [weights, setWeights] = useState(current?.weights ?? balanced);
  const [chosen, setChosen] = useState<AliasTarget[]>(current?.targets ?? [{}]);
  const [enabled, setEnabled] = useState(current?.enabled !== false);
  const [published, setPublished] = useState(current?.published !== false);
  const [weighted, setWeighted] = useState(!!current?.weighted_fallbacks);
  const [requirePrimary, setRequirePrimary] = useState(
    !!current?.require_primary,
  );
  const [retryLimits, setRetryLimits] = useState(
    current?.retry_rate_limits !== false,
  );
  const [aliasName, setAliasName] = useState(current ? name : "");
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
  const allowedModels = modelsFor(chosen, data.aliases, catalog.data ?? []);
  const performance =
    strategy === "fastest" || strategy === "highest_throughput";
  const fallbackOptions = new Set([
    ...allowedModels,
    ...(current?.fallback_model ? [current.fallback_model] : []),
  ]);
  const [rules, setRules] = useState(Object.entries(current?.task_rules ?? {}));
  const [verify, setVerify] = useState(!!current?.validate_output);
  const [requireJson, setRequireJson] = useState(
    current?.structured_output === "require",
  );
  const [searchRequired, setSearchRequired] = useState(
    !!current?.require_search,
  );
  const rollout = strategy === "canary";
  const [schema, setSchema] = useState(
    current?.output_schema
      ? JSON.stringify(current.output_schema, null, 2)
      : "",
  );
  const [checks, setChecks] = useState(current?.checks ?? []);
  const [review, setReview] = useState(!!current?.evaluator);
  const [localError, setLocalError] = useState("");
  const [aliasEffort, setAliasEffort] = useState(
    current?.reasoning_effort ?? "",
  );
  const total = Object.values(weights).reduce((a, b) => a + b, 0);
  const complete = chosen.filter((t) => !incomplete(strategy, t));
  const duplicate =
    new Set(
      complete.map((t) =>
        JSON.stringify([
          t.connection || null,
          t.alias || null,
          t.model || null,
          t.reasoning_effort || null,
        ]),
      ),
    ).size !== complete.length;
  const failover = strategy === "failover";
  const isWeighted = failover && weighted;
  const targetIssue =
    strategy === "direct" && chosen.length !== 1
      ? "Direct uses one target. Remove extra targets or change the strategy."
      : (rollout || failover || rotation(strategy)) && chosen.length < 2
        ? "Choose at least two targets."
        : duplicate
          ? "Each target and reasoning effort combination must be unique."
          : enabled && !chosen.some((t) => t.enabled !== false)
            ? "Enable a target before enabling this alias."
            : rollout && chosen.slice(0, 2).some((t) => t.enabled === false)
              ? "Both the control and candidate must be enabled."
              : aliasEffort && chosen.some((t) => t.reasoning_effort)
                ? "Set reasoning effort on individual targets or on the alias."
                : chosen.some(
                      (t) =>
                        t.alias && !canNest(data.aliases, t.alias, aliasName),
                    )
                  ? "Choose an alias that does not reference this one."
                  : aliasName === "add"
                    ? "Choose a different alias name. This name is reserved."
                    : !current && Object.hasOwn(data.aliases, aliasName)
                      ? "This name is already in use."
                      : "";
  function selectStrategy(next: AliasStrategy) {
    setStrategy(next);
    if (
      (rotation(next) || next === "failover" || next === "canary") &&
      chosen.length === 1
    )
      setChosen([...chosen, {}]);
    if (next === "direct")
      setChosen(chosen.filter((t, i) => !i || t.connection || t.alias));
  }
  if (!connections.length)
    return (
      <Panel title="No chat provider accounts">
        <Link href="/providers/connections/add">Add a provider account</Link> to
        create your first alias.
      </Panel>
    );
  return (
    <section className="panel alias-config">
      <form
        className="alias-editor alias-policy"
        onChange={(e) => {
          if (
            e.target instanceof HTMLSelectElement &&
            e.target.name === "reasoning_effort"
          )
            setAliasEffort(e.target.value);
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
          let extra: Partial<Alias>;
          try {
            extra = controls(form, checks, review, schema);
            setLocalError("");
          } catch {
            setLocalError(
              "Enter a JSON object for the schema and a JSON string, number, boolean or null for each comparison value.",
            );
            return;
          }
          const alias: Alias = {
            ...extra,
            strategy,
            decision:
              strategy === "intent" ? { connection: judge, model } : null,
            enabled,
            published,
            require_primary: failover && requirePrimary,
            weighted_fallbacks: isWeighted,
            retry_rate_limits: retryLimits,
            targets: chosen.map((t, i) => ({
              ...t,
              weight:
                strategy === "weighted_round_robin" || (isWeighted && i > 0)
                  ? (t.weight ?? 1)
                  : 1,
            })),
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
          for (const k of limitKeys) alias[k] = optional(form, k);
          void run(async () => {
            await (current ? update : create).mutateAsync({
              name: id,
              data: { alias, revision: data.revision },
            });
            visit(href(id));
          }, "Alias saved.");
        }}
      >
        <div className="alias-fields">
          <Label>
            Alias name
            <Input
              required
              name="name"
              pattern="(?!add$)[a-zA-Z0-9_\-]+"
              maxLength={48}
              placeholder="research"
              value={aliasName}
              readOnly={!!current}
              onChange={(e) => setAliasName(e.target.value)}
            />
          </Label>
          <StrategyPicker strategy={strategy} change={selectStrategy} />
          <small className="wide alias-explain">
            {strategyDescription(strategy)}
          </small>
          <Label className="wide">
            Description
            <Input
              name="description"
              placeholder="What should this alias do?"
              maxLength={512}
              defaultValue={current?.description ?? ""}
            />
          </Label>
          <div className="wide alias-switches">
            <Label className="check">
              <Input
                type="checkbox"
                checked={enabled}
                onChange={(e) => setEnabled(e.target.checked)}
              />{" "}
              Enabled
            </Label>
            <Label className="check">
              <Input
                type="checkbox"
                checked={published}
                onChange={(e) => setPublished(e.target.checked)}
              />{" "}
              Allow clients to call this alias
            </Label>
          </div>
          <small className="wide">
            {!enabled ? (
              "Disabled aliases cannot serve requests, even through another alias."
            ) : published ? (
              <>
                Use{" "}
                <code>
                  {JSON.stringify({ model: aliasName || "research" })}
                </code>{" "}
                in requests.
              </>
            ) : (
              "Internal aliases are available only through other aliases."
            )}
          </small>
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
                Only the targets below can answer.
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
          <TargetEditor
            name={aliasName}
            graph={data.aliases}
            connections={connections}
            catalog={catalog.data ?? []}
            loading={catalog.isLoading}
            strategy={strategy}
            targets={chosen}
            change={setChosen}
            weighted={weighted}
            setWeighted={setWeighted}
            requirePrimary={requirePrimary}
            setRequirePrimary={setRequirePrimary}
            fixedEffort={!!aliasEffort}
          />
          {catalog.isError && (
            <p role="alert" className="wide">
              The model catalog could not load. Check your provider accounts and
              try again.
            </p>
          )}
          {targetIssue && (
            <p className="wide" role="alert">
              {targetIssue}
            </p>
          )}
          {(strategy !== "direct" || chosen[0]?.alias) && (
            <Label className="wide check">
              <Input
                type="checkbox"
                checked={retryLimits}
                onChange={(e) => setRetryLimits(e.target.checked)}
              />
              Try another eligible target after a provider rate limit (HTTP 429)
            </Label>
          )}
          {scored(strategy) && (
            <Label className="wide check">
              <Input
                type="checkbox"
                name="prefer"
                defaultChecked={current?.prefer_subscriptions}
              />
              Prefer eligible subscriptions before comparing scores
            </Label>
          )}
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
                Zero pauses the candidate. Traffic can pause automatically if
                acceptance falls.
              </small>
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
                  ...new Set([
                    ...allowedModels,
                    ...(current?.routine_tiebreak
                      ? [current.routine_tiebreak]
                      : []),
                  ]),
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
                model has measurements, the alias uses measured performance.
              </small>
            </>
          )}
        </div>
        <div className="alias-options">
          <h2>Request settings</h2>
          <details>
            <summary>Features</summary>
            <div className="alias-fields">
              <Features alias={current} />
            </div>
          </details>
          {(!rollout || rules.length > 0) && (
            <details open={strategy === "intent" || rules.length > 0}>
              <summary>
                Task rules{rules.length ? " · " + rules.length : ""}
              </summary>
              <div className="alias-fields">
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
            <div className="alias-fields">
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
                alias={current}
                connections={connections}
                catalog={catalog.data ?? []}
                enabled={review}
                change={setReview}
              />
              <Escalation
                alias={current}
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
            <div className="alias-fields">
              <Budgets alias={current} />
            </div>
          </details>
          <details open={limitKeys.some((k) => current?.[k] != null)}>
            <summary>Candidate filters</summary>
            <div className="alias-fields">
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
          {catalog.isLoading && <small role="status">Loading models…</small>}
          <Link variant="secondary" href={current ? href(name) : "/aliases"}>
            Cancel
          </Link>
          <Button
            variant="primary"
            disabled={
              busy ||
              catalog.isLoading ||
              !!targetIssue ||
              complete.length !== chosen.length ||
              !aliasName ||
              (strategy === "intent" &&
                (!judge || !judgeModels.includes(model))) ||
              (rollout && !!rules.length) ||
              new Set(rules.map(([k]) => k)).size !== rules.length ||
              rules.some(
                ([task, order]) =>
                  !task.trim() ||
                  !order.length ||
                  order.length > 32 ||
                  order.some((m) => !allowedModels.includes(m)),
              ) ||
              (strategy === "custom" && total !== 100)
            }
          >
            Save alias
          </Button>
        </div>
      </form>
    </section>
  );
}
function Simulator({ ctx, name }: { ctx: Context; name: string }) {
  const sim = useSimulateAlias({ request: ctx.options });
  const alias = ctx.data.aliases?.[name];
  const decision = alias?.decision;
  const [task, setTask] = useState("");
  const [taskId, setTaskId] = useState("");
  const [image, setImage] = useState(false);
  const [source, setSource] = useState(false);
  const [mask, setMask] = useState(false);
  const [options, setOptions] = useState<ImageSettings>({});
  const catalog = useListModels(undefined, {
    query: { enabled: image, refetchOnWindowFocus: false },
  });
  const pairs = alias ? leaves(alias.targets, ctx.data.aliases) : [];
  const imageModels = image
    ? (catalog.data ?? []).flatMap((item) =>
        Object.entries(item.insights ?? {}).flatMap(([model, info]) =>
          pairs.some(
            (t) =>
              t.connection === item.source.split("/")[1] &&
              (!t.model || t.model === model),
          ) &&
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
    alias?.weights ??
    (alias?.strategy === "balanced" ? balanced : null);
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
    <div className="alias-simulation">
      <section className="alias-scenario">
        <h2>Simulate a request</h2>
        <p>
          {alias?.decision ? (
            <>
              Exact task rules skip classification. Otherwise each simulation,
              including reruns, sends the routing task or, when blank, the test
              prompt to {alias.decision.connection}/{alias.decision.model} using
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
          <Label className={alias?.strategy === "canary" ? "wide" : undefined}>
            Access
            <Select name="token" required={!!alias?.decision}>
              <option value="">
                {alias?.decision ? "Choose an API token" : "Workspace"}
              </option>
              {tokenOptions}
            </Select>
          </Label>
          {alias?.strategy === "canary" && (
            <Label className="wide check">
              <Input type="checkbox" name="simulate_candidate" />
              Simulate the candidate path regardless of traffic percentage
            </Label>
          )}
          <Label className={alias?.strategy === "canary" ? "wide" : undefined}>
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
                  disabled={
                    !!task.trim() || !!taskId.trim() || alias?.task_only
                  }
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
                Test the required image capabilities without sending files.
                Upload the images in Playground.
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
              {alias?.decision ? "Run decision" : "Simulate"}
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
              ["image_generation_disabled", "This alias blocks image output."],
              [
                "image_editing_disabled",
                "This alias blocks source image editing.",
              ],
              [
                "image_references_disabled",
                "This alias blocks reference images.",
              ],
              ["image_mask_disabled", "This alias blocks edit masks."],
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
              (alias?.decision
                ? "Decision failed. Check token access, output budget and workspace revision."
                : "Simulation failed. Check token access, output budget and workspace revision.")}
          </p>
        )}
      </section>
      {sim.data && (
        <section className="alias-result" aria-label="Simulation results">
          <h2 role="status">
            {sim.data[0]?.status === "selected"
              ? "Selected " + sim.data[0].connection + "/" + sim.data[0].model
              : "No eligible model"}
          </h2>
          {image &&
            winner &&
            alias.published !== false &&
            sim.variables?.data.image && (
              <OpenPlayground target={name} image={sim.variables.data.image}>
                Create image with this alias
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
              {strategies[alias?.strategy ?? "direct"]} ·{" "}
              {winner.score == null
                ? winner.reason
                : winner.score.toFixed(2) + " / 100 points"}
              {weights?.quality !== 0 &&
                winner.metrics?.quality != null &&
                " · Quality index " + winner.metrics.quality}
              {alias?.prefer_subscriptions &&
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
                {alias?.fallback_model ? (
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
                      {c.alias_path &&
                        c.alias_path.length > 1 &&
                        " · " + c.alias_path.join(" → ")}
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
        </section>
      )}
    </div>
  );
}
function Body({ ctx, view }: { ctx: Context; view: View }) {
  const { data, options, run, busy } = ctx;
  const del = useDeleteAlias({ request: options });
  const aliases = data.aliases ?? {};
  const name = recordId();
  const row = Object.hasOwn(aliases, name) ? aliases[name] : undefined;
  function actions(id: string, compact = false) {
    return (
      <div className="actions">
        {!compact && aliasStatus(aliases[id]) === "Published" && (
          <OpenPlayground target={id} />
        )}
        <Edit href={href(id)} name={id} compact={compact} />
        <Confirm
          compact={compact}
          label="Delete"
          title={"Delete alias " + id + "?"}
          busy={busy}
          action={() =>
            run(async () => {
              await del.mutateAsync({
                name: id,
                params: { revision: data.revision },
              });
              if (!compact) replacePage("/aliases");
            }, "Alias deleted.")
          }
        >
          Clients using {id} will stop working. Provider accounts remain
          available.
        </Confirm>
      </div>
    );
  }
  if (view === "list")
    return (
      <Table
        label="aliases"
        rows={Object.entries(aliases)}
        add="Add alias"
        href="/aliases"
        empty="No aliases yet. Give a model or a group of targets a single name."
        columns={[
          {
            label: "Alias",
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
            value: ([, r]) => strategies[r.strategy ?? "direct"],
          },
          {
            label: "Targets",
            value: ([, r]) => r.targets.map(targetLabel).join(", "),
            render: ([, r]) => (
              <>
                {r.targets
                  .slice(0, 2)
                  .map(targetLabel)
                  .join(r.strategy === "failover" ? " → " : ", ")}
                {r.targets.length > 2 ? " +" + (r.targets.length - 2) : ""}
              </>
            ),
          },
          {
            label: "Access",
            value: ([, r]) => aliasStatus(r),
            render: ([, r]) => (
              <span
                className={aliasStatus(r) === "Published" ? "pill" : "pill off"}
              >
                {aliasStatus(r)}
              </span>
            ),
          },
          {
            label: "Actions",
            rowAction: true,
            render: ([id]) => actions(id, true),
          },
        ]}
      />
    );
  if (view !== "add" && !row) return <Missing href="/aliases" />;
  if (view !== "detail" || !row)
    return <Editor ctx={ctx} name={name} current={row} />;
  const status = aliasStatus(row);
  const strategy = row.strategy ?? "direct";
  const parents = Object.keys(aliases).filter((n) =>
    aliases[n].targets.some((t) => t.alias === name),
  );
  return (
    <>
      <div className="record-head alias-header">
        <div className="alias-position">
          <span className={status === "Published" ? "pill" : "pill off"}>
            {status}
          </span>
          {status === "Published" ? (
            <>
              Model ID <CopyField inline label="model ID" value={name} />
            </>
          ) : (
            <span>
              {status === "Internal"
                ? "Only other aliases can call this alias."
                : "This alias is unavailable for requests."}
            </span>
          )}
        </div>
        {actions(name)}
      </div>
      {row.description && (
        <p className="alias-description">{row.description}</p>
      )}
      <AliasSections name={name} ctx={ctx}>
        <div className="alias-overview">
          <section className="alias-options">
            <h2>{strategies[strategy]}</h2>
            <p>
              {row.require_primary
                ? "The primary is required. Only a failed validation can trigger a fallback."
                : row.weighted_fallbacks
                  ? "Start with the primary. Distribute fallback requests by weight."
                  : strategyDescription(strategy)}
            </p>
            <TargetList alias={row} graph={aliases} />
            {parents.length > 0 && (
              <div className="alias-position">
                Used by <AliasLinks names={parents} />
              </div>
            )}
          </section>
          <section className="alias-options">
            <h2>Request policy</h2>
            <Facts items={policyFacts(row, strategy)} />
          </section>
        </div>
        {row.enabled !== false && <Simulator ctx={ctx} name={name} />}
      </AliasSections>
      <CostSummary filters={{ alias: name, group: "role" }} showTop />
    </>
  );
}

function policyFacts(row: Alias, strategy: AliasStrategy) {
  const facts: [string, ReactNode][] = [];
  if (strategy === "canary")
    facts.push(["Candidate traffic", (row.trial_percent ?? 0) + "%"]);
  if (row.targets.length > 1 || row.targets[0]?.alias)
    facts.push([
      "On provider rate limit",
      row.retry_rate_limits === false || row.require_primary
        ? "Stop"
        : "Try next eligible target",
    ]);
  if (row.decision) {
    facts.push([
      "Decision model",
      row.decision.connection + "/" + row.decision.model,
    ]);
    facts.push([
      "Decision cache",
      row.decision_cache_seconds
        ? row.decision_cache_seconds + " seconds"
        : "Off",
    ]);
    if (row.routine_tiebreak)
      facts.push(["Routine tie preference", row.routine_tiebreak]);
  }
  if (row.fallback_model) facts.push(["Fallback model", row.fallback_model]);
  if (row.weights)
    facts.push([
      "Weights",
      Object.entries(row.weights)
        .map(([k, v]) => k + " " + v + "%")
        .join(" · "),
    ]);
  if (row.prefer_subscriptions) facts.push(["Subscriptions", "Preferred"]);
  if (row.reasoning_effort || row.allow_reasoning === false)
    facts.push([
      "Reasoning effort",
      row.allow_reasoning === false ? "Blocked" : row.reasoning_effort,
    ]);
  const validation = [
    row.validate_output && "Check output",
    row.require_search && "Require search",
    row.output_schema &&
      (row.send_schema ? "Generate with saved schema" : "Saved schema"),
    row.checks?.length && row.checks.length + " field checks",
    row.evaluator && "Evaluator · " + row.evaluator.model,
    (row.max_attempts ?? 1) > 1 && "Up to " + row.max_attempts + " attempts",
  ]
    .filter(Boolean)
    .join(" · ");
  facts.push(["Validation", validation || "Off"]);
  facts.push(["Streaming", row.streaming === false ? "Blocked" : "Allowed"]);
  facts.push([
    "Web search",
    row.web_search === "enable"
      ? "Always on"
      : row.web_search === "deny"
        ? "Blocked"
        : "On request",
  ]);
  facts.push([
    "Structured output",
    row.structured_output === "require"
      ? "Required"
      : row.structured_output === "deny"
        ? "Blocked"
        : "On request",
  ]);
  facts.push(["Image permissions", imageSummary(row)]);
  const budgets = [
    row.deadline_ms && row.deadline_ms + " ms",
    row.max_calls && row.max_calls + " calls",
    row.max_tokens_per_call && row.max_tokens_per_call + " tokens per call",
    row.max_searches != null && row.max_searches + " searches",
    row.max_total_tokens && row.max_total_tokens + " reported tokens",
    row.max_output_tokens && row.max_output_tokens + " output tokens",
    row.max_web_operations != null &&
      row.max_web_operations + " web operations",
    row.quota_reserve_pct && row.quota_reserve_pct + "% reserve",
    row.concurrency && row.concurrency + " in flight",
    row.strict_limits && "Strict limits",
  ]
    .filter(Boolean)
    .join(" · ");
  if (budgets) facts.push(["Request limits", budgets]);
  for (const k of limitKeys)
    if (row[k] != null) facts.push([limits[k], row[k]]);
  for (const [task, models] of Object.entries(row.task_rules ?? {}))
    facts.push(["Task · " + task, models.join(" → ")]);
  return facts;
}
export function Aliases({ view }: { view: View }) {
  return (
    <Workspace
      title="Aliases"
      page={
        view === "list"
          ? undefined
          : view === "add"
            ? "Add alias"
            : view === "edit"
              ? "Edit alias"
              : () => recordId()
      }
    >
      {(ctx) => <Body ctx={ctx} view={view} />}
    </Workspace>
  );
}
