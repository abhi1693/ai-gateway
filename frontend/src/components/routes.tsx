"use client";
import { useState } from "react";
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
          .filter(([, status]) => status !== "hidden")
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
  const total = Object.values(weights).reduce((a, b) => a + b, 0);
  function toggle(list: string[], v: string) {
    return list.includes(v) ? list.filter((k) => k !== v) : [...list, v];
  }
  if (!connections.length)
    return (
      <Panel title="No chat connections">
        <Link href="/providers/connections/add">Add a connection</Link> to
        create your first route.
      </Panel>
    );
  return (
    <Panel title={current ? "route/" + name : "New route"}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          const form = new FormData(e.currentTarget);
          const id = current ? name : String(form.get("name"));
          const route: Route = {
            strategy,
            decision:
              strategy === "intent" ? { connection: judge, model } : null,
            connections: chosen.filter((n) => !n.includes("/")),
            pools: chosen
              .filter((n) => n.startsWith("pool/"))
              .map((n) => n.slice(5)),
            models: restrict ? selected : [],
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
            location.assign(href(id));
          }, "Route saved.");
        }}
      >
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
            onChange={(e) => setStrategy(e.target.value as RouteStrategy)}
          >
            {Object.entries(strategies).map(([k, label]) => (
              <option value={k} key={k}>
                {label}
              </option>
            ))}
          </Select>
        </Label>
        {strategy === "intent" && (
          <>
            <Label>
              Decision connection
              <Select
                required
                value={judge}
                onChange={(e) => {
                  setJudge(e.target.value);
                  setModel("");
                }}
              >
                <option value="">Choose a connection</option>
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
              The selected model receives the latest user message and scores the
              task before routing. This extra call can incur charges outside the
              answer cost limit. Tokens must have access to both models. Only
              the connections and pools below can answer.
            </small>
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
          {strategy === "intent"
            ? "A task wins if it leads by at least 20 percentage points or is the sole leader at 70% or higher. Other results use Balanced."
            : strategy === "balanced" || strategy === "custom"
              ? "Missing metrics earn zero points."
              : "Models without the required metric are excluded."}
        </small>
        <h3 className="wide">Connections and pools</h3>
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
          Select at least one target. A direct connection uses its own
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
        <Label className="wide check">
          <Input
            type="checkbox"
            checked={restrict}
            onChange={(e) => setRestrict(e.target.checked)}
          />
          Limit this route to selected models
        </Label>
        {restrict && (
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
        <h3 className="wide">Optional limits</h3>
        {limitKeys.map((k) => (
          <Label key={k}>
            {limits[k]}
            <Input
              name={k}
              type="number"
              placeholder="No limit"
              min={k === "min_context" || k === "max_latency_ms" ? 1 : 0}
              step={k === "max_cost_usd" || k === "min_success_pct" ? "any" : 1}
              max={k === "min_success_pct" ? 100 : undefined}
              defaultValue={current?.[k] ?? ""}
            />
          </Label>
        ))}
        <small className="wide">
          Limits require known values. Latency and success use local 24-hour
          averages. Prices use base rates and the output budget. Provider fees
          may differ.
        </small>
        <div className="wide actions">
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
              (restrict && !selected.length) ||
              (strategy === "custom" && total !== 100)
            }
          >
            Save route
          </Button>
        </div>
      </form>
    </Panel>
  );
}
function Simulator({ ctx, name }: { ctx: Context; name: string }) {
  const sim = useSimulateRoute({ request: ctx.options });
  const route = ctx.data.routes?.[name];
  const decision = route?.decision;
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
            Each simulation, including reruns, sends the prompt to{" "}
            {route.decision.connection} / {route.decision.model} using the
            selected token. Decision usage is billed. The answer model is never
            called.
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
              prompt: route?.decision ? String(form.get("prompt")) : null,
              input_tokens: Number(form.get("input")),
              output_tokens: optional(form, "output"),
              streaming: form.has("stream"),
              web_search: form.has("search"),
              structured: form.has("structured"),
              reasoning: form.has("reasoning"),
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
        {route?.decision && (
          <Label className="wide">
            Test prompt
            <Textarea
              required
              name="prompt"
              rows={3}
              maxLength={16000}
              placeholder="Describe the task to classify"
            />
          </Label>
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
        {Object.entries({
          stream: "Streaming",
          search: "Web search",
          structured: "Structured output",
          reasoning: "Reasoning effort",
        }).map(([k, v]) => (
          <Label className="check" key={k}>
            <Input name={k} type="checkbox" />
            {v}
          </Label>
        ))}
        <div className="actions wide">
          <Button variant="primary" disabled={sim.isPending}>
            {route?.decision ? "Run decision" : "Simulate"}
          </Button>
        </div>
      </form>
      {sim.isError && (
        <p role="alert">
          {route?.decision
            ? (new Map([
                [
                  "token_rate_limit",
                  "The token has reached its request rate limit.",
                ],
                [
                  "token_budget_exhausted",
                  "The token has no remaining budget.",
                ],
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
                  "The selected decision model is unavailable. Check its connection and model access.",
                ],
              ]).get(sim.error instanceof Error ? sim.error.message : "") ??
              "Decision failed. Check token access, output budget and workspace revision.")
            : "Simulation failed. Check token access, output budget and workspace revision."}
        </p>
      )}
      {sim.data && (
        <>
          <h3>
            {sim.data[0]?.status === "selected"
              ? "Selected " + sim.data[0].connection + " / " + sim.data[0].model
              : "No eligible model"}
          </h3>
          {assessment && (
            <Facts
              items={[
                ["Decision model", assessment.model],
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
              Simulated unavailable across all connections ·{" "}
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
              if (!compact) location.replace("/routes");
            }, "Route deleted.")
          }
        >
          Clients using route/{id} will stop working. Connections and pools
          remain available.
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
        empty="No routes yet. Add a route to compare models across connections."
        columns={[
          {
            label: "Route",
            value: ([id]) => id,
            render: ([id]) => <Link href={href(id)}>{id}</Link>,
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
          { label: "Actions", render: ([id]) => actions(id, true) },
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
        <Facts
          items={[
            ["Strategy", strategies[row.strategy ?? "balanced"]],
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
            ["Models", row.models?.join(", ") || "All eligible"],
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
                  : "Single metric",
            ],
            ...limitKeys.map(
              (k) =>
                [limits[k], row[k] ?? "No limit"] as [string, string | number],
            ),
          ]}
        />
      </Panel>
      <Simulator ctx={ctx} name={name} />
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
