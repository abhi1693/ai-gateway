import { useState } from "react";
import { ArrowDown, ArrowUp, GripVertical, Plus, Trash2 } from "lucide-react";
import type {
  AliasStrategy,
  AliasTarget,
  Catalog,
  WorkspaceInfo,
} from "@/lib/api/generated";
import {
  Button,
  Icon,
  IconButton,
  Input,
  Label,
  Link,
  Select,
} from "@/ui/atoms";
import { Effort } from "./alias-controls";
import { canNest, modelsFor, role, share, targetLabel } from "./alias-graph";

export const rotation = (s: AliasStrategy) =>
  s === "weighted_round_robin" || s === "round_robin";
export const scored = (s: AliasStrategy) =>
  !rotation(s) && !["direct", "canary", "failover"].includes(s);
export const allowsCatalog = (s: AliasStrategy) => rotation(s) || scored(s);

export const strategies: Record<AliasStrategy, string> = {
  direct: "Direct",
  failover: "Failover",
  round_robin: "Round-robin",
  weighted_round_robin: "Weighted round-robin",
  balanced: "Balanced",
  lowest_cost: "Lowest cost",
  fastest: "Fastest",
  highest_quality: "Highest quality",
  highest_throughput: "Highest throughput",
  intent: "Intent",
  canary: "Controlled rollout",
  custom: "Custom score",
};
const descriptions: Record<AliasStrategy, string> = {
  direct: "Always use the selected model or alias.",
  failover:
    "Start with the primary. If it cannot serve the request, try eligible fallbacks.",
  round_robin:
    "Take turns across available targets. Each target gets an equal share.",
  weighted_round_robin:
    "Split requests in proportion to each available target’s weight.",
  balanced:
    "Quality 30%, cost 25%, latency 20%, reliability 15% and throughput 10%. Missing metrics earn zero points.",
  intent:
    "Classify the task before ranking targets. Low confidence uses balanced scoring.",
  canary:
    "Send a percentage of traffic to the candidate. Additional targets are shared fallbacks.",
  custom:
    "Set the relative importance of each metric. Missing metrics earn zero points.",
  lowest_cost: "Compare estimated costs across targets with available prices.",
  fastest: "Prefer the lowest measured latency in the last 24 hours.",
  highest_quality: "Prefer the highest quality score among eligible models.",
  highest_throughput: "Prefer the highest measured output tokens per second.",
};

export function StrategyPicker({
  strategy,
  change,
}: {
  strategy: AliasStrategy;
  change: (s: AliasStrategy) => void;
}) {
  return (
    <Label>
      Strategy
      <Select
        value={strategy}
        onChange={(e) => change(e.currentTarget.value as AliasStrategy)}
      >
        {Object.entries(strategies).map(([s, label]) => (
          <option value={s} key={s}>
            {label}
          </option>
        ))}
      </Select>
    </Label>
  );
}
export function strategyDescription(strategy: AliasStrategy) {
  return descriptions[strategy];
}

type Props = {
  name: string;
  graph: WorkspaceInfo["aliases"];
  connections: string[];
  catalog: Catalog[];
  loading: boolean;
  strategy: AliasStrategy;
  targets: AliasTarget[];
  change: (targets: AliasTarget[]) => void;
  weighted: boolean;
  setWeighted: (v: boolean) => void;
  requirePrimary: boolean;
  setRequirePrimary: (v: boolean) => void;
  fixedEffort: boolean;
};

export function incomplete(strategy: AliasStrategy, t: AliasTarget) {
  return (
    !t.alias &&
    (!t.connection || (!t.model && !(allowsCatalog(strategy) && t.catalog)))
  );
}

// Catalog entries cannot start with a slash. A model named "*" remains selectable.
const allModels = "/catalog";

function blank(): AliasTarget {
  return { weight: 1, enabled: true };
}

export function TargetEditor({
  name,
  graph,
  connections,
  catalog,
  loading,
  strategy,
  targets,
  change,
  weighted,
  setWeighted,
  requirePrimary,
  setRequirePrimary,
  fixedEffort,
}: Props) {
  const [dragging, setDragging] = useState<number>();
  const multi = strategy !== "direct";
  const children = Object.keys(graph)
    .filter((id) => canNest(graph, id, name))
    .sort();
  const move = (index: number, destination: number) => {
    const next = [...targets];
    const [item] = next.splice(index, 1);
    next.splice(destination, 0, item);
    change(next);
  };
  const failover = strategy === "failover";
  return (
    <section className="wide alias-targets" aria-label="Targets">
      <div className="alias-line">
        <h3>Targets</h3>
        {multi && (
          <Button
            type="button"
            disabled={targets.length >= 512}
            onClick={() => change([...targets, blank()])}
          >
            <Icon icon={Plus} />
            {failover ? "Add fallback" : "Add target"}
          </Button>
        )}
      </div>
      {failover && (
        <Label>
          When the primary is unavailable
          <Select
            value={requirePrimary ? "stop" : weighted ? "weighted" : "priority"}
            onChange={(e) => {
              setWeighted(e.target.value === "weighted");
              setRequirePrimary(e.target.value === "stop");
            }}
          >
            <option value="priority">Try fallbacks in order</option>
            <option value="weighted">
              Distribute traffic by fallback weight
            </option>
            <option value="stop">Stop unless a validation check fails</option>
          </Select>
        </Label>
      )}
      {targets.map((t, i) => {
        const child = !!t.alias;
        const selected = child
          ? "alias:" + t.alias
          : t.connection
            ? "account:" + t.connection
            : "";
        const models = modelsFor([{ ...t, model: null }], graph, catalog);
        const showWeight =
          strategy === "weighted_round_robin" ||
          (failover && weighted && i > 0);
        const pin =
          t.catalog && allowsCatalog(strategy) ? allModels : (t.model ?? "");
        const active = t.enabled !== false;
        const put = (patch: AliasTarget) =>
          change(targets.map((v, n) => (n === i ? { ...v, ...patch } : v)));
        const label = role(strategy, i);
        const account = catalog.find(
          (c) => c.source.split("/")[1] === t.connection,
        );
        const stale = !!t.model && !loading && !models.includes(t.model);
        const catalogAllowed = allowsCatalog(strategy) && !child;
        const unavailable = child && t.alias && !children.includes(t.alias);
        return (
          <fieldset
            className="alias-target"
            key={i}
            aria-label={label}
            onDragOver={(e) => {
              if (dragging !== undefined) e.preventDefault();
            }}
            onDrop={(e) => {
              if (dragging !== undefined) {
                e.preventDefault();
                move(dragging, i);
                setDragging(undefined);
              }
            }}
          >
            <div className="alias-line">
              <div className="alias-position">
                {targets.length > 1 && (
                  <span
                    className="alias-grip"
                    aria-hidden
                    draggable
                    onDragStart={(e) => {
                      e.dataTransfer.effectAllowed = "move";
                      e.dataTransfer.setData("text/plain", String(i));
                      setDragging(i);
                    }}
                    onDragEnd={() => setDragging(undefined)}
                  >
                    <Icon icon={GripVertical} />
                  </span>
                )}
                <strong>{label}</strong>
                {(showWeight || strategy === "round_robin") && (
                  <span className="alias-share">
                    {share(failover ? targets.slice(1) : targets, t)}
                  </span>
                )}
              </div>
              <div className="alias-actions">
                {(multi || !active) && (
                  <Label className="check">
                    <Input
                      type="checkbox"
                      checked={active}
                      onChange={(e) => put({ enabled: e.target.checked })}
                    />{" "}
                    Enabled
                  </Label>
                )}
                {targets.length > 1 && (
                  <>
                    <IconButton
                      variant="quiet"
                      icon={ArrowUp}
                      label={"Move " + label + " up"}
                      disabled={!i}
                      onClick={() => move(i, i - 1)}
                    />
                    <IconButton
                      variant="quiet"
                      icon={ArrowDown}
                      label={"Move " + label + " down"}
                      disabled={i === targets.length - 1}
                      onClick={() => move(i, i + 1)}
                    />
                    <IconButton
                      variant="quiet"
                      icon={Trash2}
                      label={"Remove " + label}
                      onClick={() => change(targets.filter((_, n) => n !== i))}
                    />
                  </>
                )}
              </div>
            </div>
            <div className="alias-fields">
              <Label>
                Account or alias
                <Select
                  required
                  value={selected}
                  aria-label={label + " account or alias"}
                  onChange={(e) => {
                    const [kind, id] = e.target.value.split(":");
                    put({
                      connection: kind === "account" ? id : null,
                      alias: kind === "alias" ? id : null,
                      model: null,
                      catalog: false,
                      reasoning_effort: null,
                    });
                  }}
                >
                  <option value="" disabled>
                    Choose a target
                  </option>
                  <optgroup label="Provider accounts">
                    {connections.map((c) => (
                      <option key={c} value={"account:" + c}>
                        {c}
                      </option>
                    ))}
                  </optgroup>
                  {!!children.length && (
                    <optgroup label="Aliases">
                      {children.map((n) => (
                        <option key={n} value={"alias:" + n}>
                          {n} · Alias
                          {graph[n].enabled === false ? " (disabled)" : ""}
                        </option>
                      ))}
                    </optgroup>
                  )}
                  {unavailable && (
                    <option disabled value={selected}>
                      {t.alias} · Unavailable
                    </option>
                  )}
                </Select>
              </Label>
              <Label>
                {child ? "Model filter" : "Model"}
                <Select
                  value={pin}
                  required={!child}
                  disabled={!selected || (loading && !models.length && !pin)}
                  aria-label={label + (child ? " model filter" : " model")}
                  onChange={(e) =>
                    put({
                      model:
                        e.target.value === allModels
                          ? null
                          : e.target.value || null,
                      catalog: e.target.value === allModels,
                      reasoning_effort: null,
                    })
                  }
                >
                  <option value="" disabled={!child}>
                    {child
                      ? "Use alias selection"
                      : !selected
                        ? "Choose an account first"
                        : loading
                          ? "Loading models…"
                          : models.length
                            ? "Choose a model"
                            : "No enabled models"}
                  </option>
                  {catalogAllowed && (
                    <option value={allModels}>All eligible models</option>
                  )}
                  {t.model && !models.includes(t.model) && (
                    <option value={pin} disabled>
                      {pin}
                      {loading ? "" : " · Unavailable"}
                    </option>
                  )}
                  {models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </Select>
              </Label>
              {(!fixedEffort || t.reasoning_effort) && (
                <Effort
                  label="Reasoning effort"
                  value={t.reasoning_effort}
                  levels={
                    account && t.model
                      ? (account.insights?.[t.model]?.reasoning_efforts ??
                        undefined)
                      : undefined
                  }
                  change={(reasoning_effort) => put({ reasoning_effort })}
                />
              )}
              {showWeight && (
                <Label>
                  Weight
                  <Input
                    required
                    type="number"
                    min={1}
                    max={10000}
                    step={1}
                    value={t.weight === 0 ? "" : (t.weight ?? 1)}
                    onChange={(e) => put({ weight: Number(e.target.value) })}
                  />
                </Label>
              )}
            </div>
            {stale ? (
              <small role="status">
                This model is unavailable in the current catalog. Select another
                model or restore access.
              </small>
            ) : account?.error ? (
              <small role="status">
                This account’s catalog could not load. Check the provider
                account before choosing a model.
              </small>
            ) : (
              child &&
              t.alias && (
                <small>
                  <Link href={"/aliases/" + t.alias}>View {t.alias}</Link> ·{" "}
                  {graph[t.alias]?.enabled === false
                    ? "Disabled"
                    : strategies[graph[t.alias]?.strategy ?? "direct"]}
                </small>
              )
            )}
          </fieldset>
        );
      })}
      {multi && targets.length > 1 && (
        <small>Failover stops once output reaches the client.</small>
      )}
    </section>
  );
}

export function TargetList({
  alias,
  graph,
}: {
  alias: WorkspaceInfo["aliases"][string];
  graph: WorkspaceInfo["aliases"];
}) {
  return (
    <ol className="alias-summary">
      {alias.targets.map((t, i) => (
        <li key={i}>
          <span>{role(alias.strategy, i)}</span>
          {t.alias ? (
            <Link href={"/aliases/" + t.alias}>{targetLabel(t)}</Link>
          ) : (
            <strong>{targetLabel(t)}</strong>
          )}
          <span>
            {[
              t.reasoning_effort,
              t.enabled === false
                ? "Disabled"
                : t.alias && graph[t.alias]?.enabled === false
                  ? "Alias disabled"
                  : rotation(alias.strategy ?? "direct")
                    ? share(alias.targets, t)
                    : alias.weighted_fallbacks && i > 0
                      ? share(alias.targets.slice(1), t)
                      : null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </span>
        </li>
      ))}
    </ol>
  );
}
