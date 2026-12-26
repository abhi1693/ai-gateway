"use client";
import { notifyError } from "@/ui/feedback";
import { ErrorToast } from "@/ui/organisms/notifications";

import { EvaluationResults } from "./evaluation-results";
import { Checkbox } from "@/ui/molecules/fields";
import { useEffect, useRef, useState } from "react";
import { Form, Button, Input, Label, Textarea } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { useEvaluateAlias, type Trial } from "@/lib/api/generated";
import { useTargetCatalog } from "@/features/playground/inference";
import type { Context } from "@/features/workspace/context";
import type { Row } from "./evaluation";

type Example = Pick<
  Trial,
  "request" | "expected_json" | "contains" | "require_search"
>;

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
    throw new Error("Provide between 1 and 50 evaluation cases.");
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
        ["model", "provider", "stream", "stream_options"].some(
          (k) => k in request,
        )
      )
        throw new Error(
          "Each case needs messages and must omit model, provider and streaming options.",
        );
      if (task_id) request.task_id ??= task_id;
      if (intent && task) request.routing_task ??= task;
      return { request, expected_json, contains, require_search };
    },
  );
}

// Alternate the first target so neither consistently gets a warm cache.
function* trials(cases: Example[], targets: string[], runs: number) {
  for (let i = 0; i < runs; i++) {
    for (const [index, example] of cases.entries()) {
      const order = (i + index) % 2 ? [...targets].reverse() : targets;
      for (const target of order) {
        yield { example, target, number: index + 1, repeat: i + 1 };
      }
    }
  }
}

export function AliasEvaluation({
  ctx,
  name,
}: Readonly<{ ctx: Context; name: string }>) {
  const [value, setValue] = useState(sample);
  const [rows, setRows] = useState<Row[]>([]);

  const [planned, setPlanned] = useState(0);
  const [controller, setController] = useState(() => new AbortController());
  const [live, setLive] = useState(false);
  const [baseline, setBaseline] = useState("");
  const [repeats, setRepeats] = useState(1);
  const [token, setToken] = useState("");
  const catalog = useTargetCatalog(ctx, token);
  const direct = (catalog.data ?? [])
    .filter((item) => !item.is_alias)
    .map((item) => item.id);
  const unavailable = !!baseline && !direct.includes(baseline);
  const [consent, setConsent] = useState(false);
  const evaluate = useEvaluateAlias({
    request: { ...ctx.options, signal: controller.signal },
    mutation: { gcTime: 0, retry: false },
  });
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  const running = planned > 0;
  let cases: Example[] = [];
  try {
    cases = parse(value, ctx.data.aliases?.[name]?.strategy === "intent");
  } catch {}
  const targets = [name, ...(baseline.trim() ? [baseline.trim()] : [])];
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
  const runs = live ? repeats : 1;
  const count = cases.length * targets.length * runs;
  const disabled =
    unavailable ||
    unsupportedBaseline ||
    count < 1 ||
    count > 100 ||
    !token ||
    (live && !consent);
  async function run() {
    if (active.current || disabled) return;
    active.current = controller;

    setRows([]);
    setPlanned(count);
    try {
      for (const { example, target, number, repeat } of trials(
        cases,
        targets,
        runs,
      )) {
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
          { ...result, target, example: number, repeat },
        ]);
        if ([401, 403, 409, 429].includes(result.status)) {
          notifyError("Stopped after a permission, policy or capacity error.");
          return;
        }
      }
    } catch {
      notifyError(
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
  function tokenPlaceholder() {
    if (!token) return "Choose a token first";
    if (catalog.isLoading) return "Loading targets…";
    return direct.length ? "No baseline" : "No direct targets available";
  }
  return (
    <>
      <p>
        Check request compatibility or compare a curated dataset against a
        direct baseline. Only a live run sends prompts to providers.
      </p>
      <Form
        className="alias-editor"
        onChange={() => {
          if (!running) {
            setRows([]);
          }
        }}
        onSubmit={() => {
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
            <option value="">{tokenPlaceholder()}</option>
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
            <ErrorToast message="Couldn’t load baselines. Check this token’s provider access." />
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
          must pass the case’s JSON checks. Only the named alias receives task
          hints. Results exclude messages and answers. For image requests,
          acceptance checks delivery only. Use Playground to upload images,
          inspect the result and download it.
        </small>
        {unsupportedBaseline && (
          <small className="wide" role="alert">
            Direct baselines cannot enforce per-request alias limits. Remove the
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
          <Checkbox
            className="wide"
            checked={consent}
            disabled={running}
            onChange={(e) => setConsent(e.target.checked)}
          >
            Send {count} requests using this token. Classifiers, retries and
            evaluators can add charges.
          </Checkbox>
        )}
        <div className="wide actions">
          {running ? (
            <>
              <output>
                {rows.length} / {planned}
              </output>
              <Button
                type="button"
                onClick={(event) => {
                  // Aborting can swap this control back to submit before the
                  // browser performs the click's default action.
                  event.preventDefault();
                  controller.abort();
                }}
              >
                Stop
              </Button>
            </>
          ) : (
            <>
              {count > 100 && <small>Limit this run to 100 requests.</small>}
              <Button type="submit" variant="primary" disabled={disabled}>
                {live ? "Run comparison" : "Check requests"}
              </Button>
            </>
          )}
        </div>
      </Form>

      {rows.length > 0 && (
        <EvaluationResults rows={rows} live={live} name={name} />
      )}
    </>
  );
}
