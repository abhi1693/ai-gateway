"use client";
import { useEffect, useRef, useState } from "react";
import { Button, Input, Label, Link, Select, Textarea } from "@/ui/atoms";
import { useEvaluateRoute, type Result, type Trial } from "@/lib/api/generated";
import { useTargetCatalog } from "./inference";
import { Table } from "./resources";
import type { Context } from "./workspace";

type Example = Pick<
  Trial,
  "request" | "expected_json" | "contains" | "require_search"
>;
type Row = Result & { target: string; example: number; repeat: number };
const sample = JSON.stringify(
  [
    {
      request: {
        messages: [{ role: "user", content: "What is the capital of France?" }],
      },
      contains: ["Paris"],
    },
  ],
  null,
  2,
);

function parse(value: string, intent: boolean): Example[] {
  const raw = JSON.parse(value);
  const cases = Array.isArray(raw) ? raw : raw.cases;
  if (!Array.isArray(cases) || !cases.length || cases.length > 50)
    throw new Error();
  return cases.map(
    ({
      request,
      expected_json,
      contains,
      require_search,
      task_id,
      task,
    }: Example & { task_id?: string; task?: string }) => {
      if (
        !Array.isArray(request?.messages) ||
        !request.messages.length ||
        ["model", "provider", "pool", "stream", "stream_options"].some(
          (k) => k in request,
        )
      )
        throw new Error();
      if (task_id) request.task_id ??= task_id;
      if (intent && task) request.routing_task ??= task;
      return { request, expected_json, contains, require_search };
    },
  );
}

function Summary({ rows }: { rows: Row[] }) {
  return (
    <Table
      label="comparisons"
      rows={[...new Set(rows.map((r) => r.target))].map((target) => {
        const group = rows.filter((r) => r.target === target);
        const valid = group.filter((r) => r.accepted);
        const times = valid.map((r) => r.elapsed_ms).sort((a, b) => a - b);
        return {
          target,
          accepted: valid.length + " / " + group.length,
          retries: group.reduce((sum, r) => sum + (r.retries ?? 0), 0),
          p95: times.length
            ? times[Math.ceil(times.length * 0.95) - 1] + " ms"
            : "—",
          tokens:
            valid.length && group.every((r) => r.tokens != null)
              ? Math.round(
                  group.reduce((sum, r) => sum + r.tokens!, 0) / valid.length,
                ).toLocaleString()
              : "Unknown",
          cost:
            valid.length && group.every((r) => r.usage_estimate_usd != null)
              ? "$" +
                (
                  group.reduce((sum, r) => sum + r.usage_estimate_usd!, 0) /
                  valid.length
                ).toFixed(8)
              : "Unknown",
        };
      })}
      empty="No trials."
      columns={[
        { label: "Target", value: (r) => r.target },
        { label: "Accepted", value: (r) => r.accepted },
        { label: "Latency p95", value: (r) => r.p95 },
        { label: "Retries", value: (r) => r.retries },
        { label: "Tokens / accepted", value: (r) => r.tokens },
        { label: "USD / accepted", value: (r) => r.cost },
      ]}
    />
  );
}

export function RouteEvaluation({ ctx, name }: { ctx: Context; name: string }) {
  const [value, setValue] = useState(sample);
  const [rows, setRows] = useState<Row[]>([]);
  const [error, setError] = useState("");
  const [planned, setPlanned] = useState(0);
  const [controller, setController] = useState(() => new AbortController());
  const [live, setLive] = useState(false);
  const [baseline, setBaseline] = useState("");
  const [repeats, setRepeats] = useState(1);
  const [token, setToken] = useState("");
  const catalog = useTargetCatalog(ctx, token);
  const direct = (catalog.data ?? []).filter(
    (id) => id.startsWith("provider/") || id.startsWith("pool/"),
  );
  const unavailable = !!baseline && !direct.includes(baseline);
  const [consent, setConsent] = useState(false);
  const evaluate = useEvaluateRoute({
    request: { ...ctx.options, signal: controller.signal },
    mutation: { gcTime: 0, retry: false },
  });
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  const running = planned > 0;
  let cases: Example[] = [];
  try {
    cases = parse(value, ctx.data.routes?.[name]?.strategy === "intent");
  } catch {}
  const targets = [
    "route/" + name,
    ...(baseline.trim() ? [baseline.trim()] : []),
  ];
  const unsupportedBaseline =
    !!baseline.trim() &&
    cases.some(({ request }) =>
      [
        "max_searches",
        "max_calls",
        "max_web_operations",
        "max_tokens_per_call",
        "max_total_tokens",
        "deadline_ms",
      ].some((field) => field in request),
    );
  const count = cases.length * targets.length * (live ? repeats : 1);
  async function run() {
    if (
      active.current ||
      unavailable ||
      unsupportedBaseline ||
      count < 1 ||
      count > 100 ||
      !token ||
      (live && !consent)
    )
      return;
    active.current = controller;
    setError("");
    setRows([]);
    setPlanned(count);
    try {
      for (let i = 0; i < (live ? repeats : 1); i++) {
        for (const [index, example] of cases.entries()) {
          const order = (i + index) % 2 ? [...targets].reverse() : targets;
          for (const target of order) {
            if (controller.signal.aborted) return;
            const result = await evaluate.mutateAsync({
              name,
              data: {
                ...example,
                revision: ctx.data.revision,
                token_id: token,
                target,
                execute: live,
              },
            });
            setRows((old) => [
              ...old,
              { ...result, target, example: index + 1, repeat: i + 1 },
            ]);
            if ([401, 403, 409, 429].includes(result.status)) {
              setError("Stopped after a permission, policy or capacity error.");
              return;
            }
          }
        }
      }
    } catch {
      setError(
        controller.signal.aborted
          ? "Stopped. In-flight provider calls may still incur charges."
          : "Trial failed. Check the dataset, token and workspace revision.",
      );
    } finally {
      active.current = null;
      setPlanned(0);
      setConsent(false);
      setController(new AbortController());
      evaluate.reset();
    }
  }
  return (
    <>
      <p>
        Check request compatibility or compare a curated dataset against a
        direct baseline. Only a live run sends prompts to providers.
      </p>
      <form
        className="route-editor"
        onChange={() => {
          if (!running) {
            setRows([]);
            setError("");
          }
        }}
        onSubmit={(e) => {
          e.preventDefault();
          void run();
        }}
      >
        <Label>
          Evaluation token
          <Select
            required
            disabled={running}
            value={token}
            onChange={(e) => {
              setToken(e.target.value);
              setBaseline("");
              setConsent(false);
            }}
          >
            <option value="">Choose an API token</option>
            {ctx.data.tokens.map((t) => (
              <option
                key={t.id}
                value={t.id}
                disabled={
                  !!t.policy.paused ||
                  (!!t.policy.expires && t.policy.expires * 1000 <= Date.now())
                }
              >
                {t.name}
              </option>
            ))}
          </Select>
        </Label>
        <Label>
          Direct baseline (optional)
          <Select
            disabled={running || !token || (!direct.length && !baseline)}
            value={baseline}
            onChange={(e) => {
              setBaseline(e.target.value);
              setConsent(false);
            }}
          >
            <option value="">
              {!token
                ? "Choose a token first"
                : catalog.isLoading
                  ? "Loading targets…"
                  : direct.length
                    ? "No baseline"
                    : "No direct targets available"}
            </option>
            {unavailable && (
              <option value={baseline} disabled>
                Unavailable baseline
              </option>
            )}
            {direct.map((id) => (
              <option key={id} value={id}>
                {id}
              </option>
            ))}
          </Select>
          {unavailable && (
            <small role="alert">
              This baseline is no longer available. Clear it or choose another
              target.
            </small>
          )}
          {catalog.isError && (
            <small role="alert">
              Couldn’t load baselines. Check this token’s provider access.
            </small>
          )}
        </Label>
        <Label className="wide">
          Cases (JSON)
          <Textarea
            rows={9}
            className="json-input"
            disabled={running}
            value={value}
            maxLength={8 * 1024 ** 2}
            onChange={(e) => {
              setValue(e.target.value);
              setConsent(false);
            }}
            spellCheck={false}
          />
        </Label>
        <small className="wide">
          Use up to 50 cases. Include messages in request, and optionally
          contains, expected_json or require_search for acceptance. Both targets
          must pass the case’s JSON checks. Only the named route receives task
          hints. Results exclude messages and answers. For image requests,
          acceptance checks delivery only. Use Playground to upload images,
          inspect the result and download it.
        </small>
        {unsupportedBaseline && (
          <small className="wide" role="alert">
            Direct baselines cannot enforce per-request route limits. Remove the
            baseline to keep these limits.
          </small>
        )}
        {!cases.length && (
          <small role="alert">
            Enter an array of cases with request.messages. Omit model and
            streaming fields.
          </small>
        )}
        <Label>
          Mode
          <Select
            disabled={running}
            value={live ? "live" : "preview"}
            onChange={(e) => {
              setLive(e.target.value === "live");
              setConsent(false);
            }}
          >
            <option value="preview">Preflight only</option>
            <option value="live">Live comparison</option>
          </Select>
        </Label>
        {live && (
          <Label>
            Repeats
            <Input
              required
              type="number"
              min={1}
              max={10}
              disabled={running}
              value={repeats || ""}
              onChange={(e) => {
                setRepeats(Number(e.target.value));
                setConsent(false);
              }}
            />
          </Label>
        )}
        {live && (
          <Label className="wide check">
            <Input
              type="checkbox"
              checked={consent}
              disabled={running}
              onChange={(e) => setConsent(e.target.checked)}
            />
            Send {count} requests using this token. Classifiers, retries and
            evaluators can add charges.
          </Label>
        )}
        <div className="wide actions">
          {running ? (
            <>
              <span role="status">
                {rows.length} / {planned}
              </span>
              <Button type="button" onClick={() => controller.abort()}>
                Stop
              </Button>
            </>
          ) : (
            <>
              {count > 100 && <small>Limit this run to 100 requests.</small>}
              <Button
                variant="primary"
                disabled={
                  unavailable ||
                  unsupportedBaseline ||
                  !count ||
                  count > 100 ||
                  !token ||
                  (live && !consent)
                }
              >
                {live ? "Run comparison" : "Check requests"}
              </Button>
            </>
          )}
        </div>
      </form>
      {error && <p role="alert">{error}</p>}
      {rows.length > 0 && (
        <>
          <div className="row">
            <h3>{live ? "Comparison" : "Compatibility"}</h3>
            <Link
              variant="secondary"
              download={name + "-results.json"}
              href={
                "data:application/json;charset=utf-8," +
                encodeURIComponent(JSON.stringify(rows, null, 2))
              }
            >
              Export results
            </Link>
          </div>
          {live && <Summary rows={rows} />}
          <Table
            label="trial results"
            rows={rows}
            empty="No results."
            columns={[
              {
                label: "Case",
                value: (r) => r.example,
                render: (r) => r.example + " · Run " + r.repeat,
              },
              {
                label: "Target",
                value: (r) => r.target,
                render: (r) => (
                  <>
                    {r.target}
                    <small>
                      {[r.model, r.variant].filter(Boolean).join(" · ")}
                    </small>
                  </>
                ),
              },
              {
                label: "Outcome",
                render: (r) =>
                  r.error ||
                  (r.accepted
                    ? live
                      ? "Accepted"
                      : "Compatible"
                    : "Rejected"),
              },
              {
                label: "Time",
                value: (r) => r.elapsed_ms,
                render: (r) => r.elapsed_ms + " ms",
              },
              {
                label: "Details",
                render: (r) =>
                  r.preflight ? (
                    <details>
                      <summary>Inspect</summary>
                      <pre>{JSON.stringify(r.preflight, null, 2)}</pre>
                    </details>
                  ) : (
                    <small>{r.trace_id ?? "—"}</small>
                  ),
              },
            ]}
          />
        </>
      )}
    </>
  );
}
