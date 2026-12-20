import { useRef, useState } from "react";
import { Button, Input, Label, Select, Textarea } from "@/ui/atoms";
import type { Check, Route, Step, Catalog } from "@/lib/api/generated";
import { imageKeys, imageLabels } from "./image-features";

const levels = [
  "none",
  "minimal",
  "low",
  "medium",
  "high",
  "xhigh",
  "max",
  "ultra",
  "persistent",
];
export function Effort({
  name,
  value,
  label = "Reasoning effort",
  levels: choices = levels,
  change,
}: {
  name?: string;
  value?: string | null;
  label?: string;
  levels?: string[];
  change?: (value: string | null) => void;
}) {
  return (
    <Label>
      {label}
      <Select
        name={name}
        {...(change
          ? {
              value: value ?? "",
              onChange: (e) => change(e.target.value || null),
            }
          : { defaultValue: value ?? "" })}
      >
        <option value="">{change ? "Inherit route" : "Model default"}</option>
        {[...new Set([...choices, ...(value ? [value] : [])])].map((v) => (
          <option key={v} value={v}>
            {v}
          </option>
        ))}
      </Select>
    </Label>
  );
}

export function Steps({
  steps,
  change,
  available,
  catalog,
}: {
  steps: Step[];
  change: (steps: Step[]) => void;
  available: string[];
  catalog: Catalog[];
}) {
  return (
    <div className="wide route-steps">
      {steps.map((step, index) => {
        const facts = catalog
          .filter(
            (c) =>
              c.models?.[step.model] && c.models?.[step.model] !== "hidden",
          )
          .map((c) => c.insights?.[step.model]?.reasoning_efforts);
        const supported =
          facts.length && facts.every((v) => Array.isArray(v))
            ? [...new Set(facts.flatMap((v) => v ?? []))]
            : undefined;
        return (
          <div className="row" key={index}>
            <strong>
              {index + 1}. {step.model}
              {!available.includes(step.model) ? " · unavailable" : ""}
            </strong>
            <Effort
              label={"Step " + (index + 1) + " effort"}
              value={step.reasoning_effort}
              levels={supported}
              change={(v) =>
                change(
                  steps.map((s, i) =>
                    i === index ? { ...step, reasoning_effort: v } : s,
                  ),
                )
              }
            />
            <div className="actions">
              <Button
                type="button"
                disabled={!index}
                onClick={() => {
                  const next = [...steps];
                  [next[index - 1], next[index]] = [
                    next[index],
                    next[index - 1],
                  ];
                  change(next);
                }}
              >
                Move up
              </Button>
              <Button
                type="button"
                onClick={() => change(steps.filter((_, i) => i !== index))}
              >
                Remove
              </Button>
            </div>
          </div>
        );
      })}
      <Label>
        Add model in priority order
        <Select
          value=""
          disabled={steps.length >= 32}
          onChange={(e) => {
            if (e.target.value) change([...steps, { model: e.target.value }]);
          }}
        >
          <option value="">Choose a model</option>
          {available.sort().map((m) => (
            <option value={m} key={m}>
              {m}
            </option>
          ))}
        </Select>
        <small>
          Repeat a model with a different effort to escalate on validation
          failure.
        </small>
      </Label>
    </div>
  );
}

export function Features({ route }: { route?: Route }) {
  return (
    <>
      <Label>
        Web search
        <Select name="web_search" defaultValue={route?.web_search ?? "allow"}>
          <option value="allow">When requested</option>
          <option value="enable">Enable on every request</option>
          <option value="deny">Disabled</option>
        </Select>
      </Label>
      <Label>
        Structured output
        <Select
          name="structured_output"
          defaultValue={route?.structured_output ?? "allow"}
        >
          <option value="allow">When requested</option>
          <option value="require">Require JSON</option>
          <option value="deny">Disabled</option>
        </Select>
      </Label>
      <Label className="check">
        <Input
          type="checkbox"
          name="streaming"
          defaultChecked={route?.streaming ?? true}
        />
        Allow streaming
      </Label>
      <Effort
        name="reasoning_effort"
        value={route?.reasoning_effort}
        label="Route effort"
      />
      {imageKeys.map((key) => (
        <Label className="check" key={key}>
          <Input
            type="checkbox"
            name={key}
            defaultChecked={route?.[key] ?? true}
          />
          Allow {imageLabels[key].toLowerCase()}
        </Label>
      ))}
      <small className="wide">
        Image output is required for edits. Masks require a source image.
        Provider account, model and pool permissions still apply. Conflicting
        effort requests are rejected. Web search may send queries to external
        services.
      </small>
    </>
  );
}

const operators: Record<Check["operator"], string> = {
  exists: "Field exists",
  equals: "Equals a value",
  contains: "Array contains a value",
  equals_field: "Equals another field",
  matches_input: "Matches input field",
  grounded_in: "Text appears in input",
  subset_of: "Values belong to input list",
};

export function Checks({
  items,
  change,
}: {
  items: Check[];
  change: (items: Check[]) => void;
}) {
  // The JSON literal input is uncontrolled. Preserve its association when
  // removing a preceding row, including an unfinished literal.
  const [ids, setIds] = useState(() => items.map((_, i) => i));
  const next = useRef(items.length);
  return (
    <div className="wide route-checks">
      {items.map((item, i) => {
        const update = (v: Check) =>
          change(items.map((row, k) => (k === i ? v : row)));
        return (
          <div className="row" key={ids[i]}>
            <Label>
              Output pointer
              <Input
                value={item.path}
                maxLength={256}
                placeholder="/summary"
                onChange={(e) => update({ ...item, path: e.target.value })}
              />
            </Label>
            <Label>
              Check
              <Select
                value={item.operator}
                onChange={(e) =>
                  update({
                    path: item.path,
                    operator: e.target.value as Check["operator"],
                  })
                }
              >
                {Object.entries(operators).map(([k, v]) => (
                  <option value={k} key={k}>
                    {v}
                  </option>
                ))}
              </Select>
            </Label>
            {item.operator === "exists" ? null : item.operator === "equals" ||
              item.operator === "contains" ? (
              <Label>
                Value as JSON
                <Input
                  required
                  name={"literal-" + i}
                  defaultValue={JSON.stringify(item.value ?? null)}
                  placeholder={'"accepted"'}
                />
              </Label>
            ) : (
              <Label>
                {item.operator === "equals_field"
                  ? "Other output pointer"
                  : "Input pointer"}
                <Input
                  maxLength={256}
                  placeholder="/evidence"
                  value={item.source ?? ""}
                  onChange={(e) => update({ ...item, source: e.target.value })}
                />
              </Label>
            )}
            <Button
              type="button"
              onClick={() => {
                setIds(ids.filter((_, k) => k !== i));
                change(items.filter((_, k) => k !== i));
              }}
            >
              Remove check
            </Button>
          </div>
        );
      })}
      <div className="row">
        <small>
          Use JSON pointers. An empty pointer selects the whole document. Input
          checks read the last user message as JSON.
        </small>
        <Button
          disabled={items.length >= 16}
          type="button"
          onClick={() => {
            setIds([...ids, next.current++]);
            change([...items, { path: "", operator: "exists" }]);
          }}
        >
          Add field check
        </Button>
      </div>
    </div>
  );
}

type Failure = NonNullable<Route["escalate_on"]>[number];
const failures: Record<Failure, string> = {
  empty_output: "Empty answer",
  incomplete_output: "Incomplete answer",
  invalid_json_object: "Invalid JSON",
  schema_mismatch: "Schema mismatch",
  search_missing: "Missing search",
  check_failed: "Failed field check",
  evaluation_failed: "Evaluator rejection",
};
export function Escalation({
  route,
  enabled,
}: {
  route?: Route;
  enabled: boolean;
}) {
  const [count, setCount] = useState(route?.max_attempts ?? 1);
  if (!enabled) return null;
  return (
    <>
      <Label>
        Maximum answer attempts
        <Select
          name="attempts"
          value={count}
          onChange={(e) => setCount(Number(e.target.value))}
        >
          <option value={1}>1 · No retry</option>
          <option value={2}>2</option>
          <option value={3}>3</option>
        </Select>
      </Label>
      <small>
        Checks buffer streams. Another attempt can send the original request to
        another eligible provider and incur charges.
      </small>
      {count > 1 && (
        <fieldset className="wide">
          <legend>Retry on</legend>
          <div className="token-limits">
            {Object.entries(failures).map(([k, v]) => (
              <Label key={k} className="check">
                <Input
                  type="checkbox"
                  name="escalate_on"
                  value={k}
                  defaultChecked={
                    route?.escalate_on?.includes(k as Failure) ?? true
                  }
                />
                {v}
              </Label>
            ))}
          </div>
          <small>
            Refusals, timeouts and provider errors always stop the request.
          </small>
        </fieldset>
      )}
    </>
  );
}

export function EvaluationModel({
  route,
  connections,
  catalog,
  enabled,
  change,
}: {
  route?: Route;
  connections: string[];
  catalog: Catalog[];
  enabled: boolean;
  change: (checked: boolean) => void;
}) {
  const [connection, setConnection] = useState(
    route?.evaluator?.connection ?? "",
  );
  const models = Object.entries(
    catalog.find((c) => c.source.split("/")[1] === connection)?.models ?? {},
  ).filter(([, s]) => s !== "hidden" && s !== "disabled");
  return (
    <>
      <Label className="wide check">
        <Input
          type="checkbox"
          checked={enabled}
          onChange={(e) => change(e.target.checked)}
        />
        Review each answer with a model
      </Label>
      {enabled && (
        <>
          <small className="wide">
            The selected evaluator receives the latest user message and proposed
            answer. Each review uses the caller’s grants and budget. A model
            verdict can be wrong.
          </small>
          <Label>
            Evaluator provider account
            <Select
              name="review_connection"
              required
              value={connection}
              onChange={(e) => setConnection(e.target.value)}
            >
              <option value="">Choose a provider account</option>
              {connections.map((v) => (
                <option value={v} key={v}>
                  {v}
                </option>
              ))}
            </Select>
          </Label>
          <Label>
            Evaluator model
            <Select
              required
              name="review_model"
              key={connection + models.length}
              defaultValue={
                connection === route?.evaluator?.connection
                  ? route?.evaluator?.model
                  : ""
              }
            >
              <option value="">Choose a model</option>
              {models.map(([v]) => (
                <option key={v} value={v}>
                  {v}
                </option>
              ))}
            </Select>
          </Label>
          <Label className="wide">
            Acceptance criteria
            <Textarea
              required
              name="criteria"
              rows={3}
              maxLength={1024}
              defaultValue={route?.evaluator?.criteria}
              placeholder="Every claim must be supported by the supplied evidence."
            />
          </Label>
        </>
      )}
    </>
  );
}

const budgets = [
  ["max_output_tokens", "Output tokens per answer", 1, 131072],
  ["max_calls", "All model calls per request", 1, 7],
  ["max_tokens_per_call", "Reported tokens per call", 1, 1000000000],
  ["max_total_tokens", "Total reported tokens", 1, 1000000000],
  ["max_searches", "Web searches across attempts", 0, 1000],
  ["max_web_operations", "Web operations across attempts", 0, 1000],
  ["deadline_ms", "Request deadline (ms)", 100, 3600000],
  ["quota_reserve_pct", "Keep quota in reserve (%)", 0, 99],
  ["concurrency", "Concurrent requests", 1, 256],
] as const;

export function Budgets({ route }: { route?: Route }) {
  return (
    <>
      {budgets.map(([k, label, min, max]) => (
        <Label key={k}>
          {label}
          <Input
            type="number"
            min={min}
            max={max}
            name={k}
            defaultValue={route?.[k] ?? ""}
            placeholder="No limit"
          />
        </Label>
      ))}
      <small className="wide">
        An output cap excludes Codex. A quota reserve requires current provider
        limits. Calls include classification, answers and evaluation. The
        gateway stops delivery and further calls when reported usage exceeds a
        limit. Web operations include searches, page opens and finds. Providers
        may already have charged for the last operation.
      </small>
      <Label className="check wide">
        <Input
          name="strict_limits"
          type="checkbox"
          defaultChecked={route?.strict_limits}
        />
        Reject requests when a configured budget can only be estimated or
        observed
      </Label>
    </>
  );
}

export function controls(
  form: FormData,
  checks: Check[],
  reviewing: boolean,
  schema: string,
): Partial<Route> {
  const text = (key: string) => String(form.get(key) ?? "").trim();
  const output = schema.trim() ? JSON.parse(schema) : null;
  if (
    schema.trim() &&
    (!output || typeof output !== "object" || Array.isArray(output))
  )
    throw new Error("schema");
  return {
    description: text("description"),
    ...Object.fromEntries(
      budgets.map(([k]) => [
        k,
        text(k) ? Number(text(k)) : k === "quota_reserve_pct" ? 0 : null,
      ]),
    ),
    strict_limits: form.has("strict_limits"),
    streaming: form.has("streaming"),
    ...Object.fromEntries(imageKeys.map((k) => [k, form.has(k)])),
    structured_output: text("structured_output") as Route["structured_output"],
    web_search: text("web_search") as Route["web_search"],
    reasoning_effort: text("reasoning_effort") || null,
    task_only: form.has("task_only"),
    output_schema: output,
    send_schema: !!output && form.has("send_schema"),
    checks: checks.map((v, i) => {
      if (v.operator === "equals" || v.operator === "contains") {
        const value = JSON.parse(text("literal-" + i));
        if (value !== null && typeof value === "object")
          throw new Error("value");
        return { ...v, value };
      }
      return v.operator === "exists" ? v : { ...v, source: v.source ?? "" };
    }),
    evaluator: reviewing
      ? {
          connection: text("review_connection"),
          model: text("review_model"),
          criteria: text("criteria"),
        }
      : null,
    max_attempts: Number(text("attempts")) || 1,
    escalate_on:
      Number(text("attempts")) > 1
        ? (form.getAll("escalate_on") as Failure[])
        : null,
  };
}
