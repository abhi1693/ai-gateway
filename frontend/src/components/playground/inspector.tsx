import {
  ExecutionCost,
  Summary as CostSummary,
  defaultRange,
} from "../costs/shared";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpRight,
  CheckCheck,
  Plus,
  RotateCcw,
  Trash2,
  X,
} from "lucide-react";
import {
  Button,
  Icon,
  IconButton,
  Input,
  Label,
  Link,
  Select,
  Textarea,
} from "@/ui/atoms";
import { CopyButton, Field } from "@/ui/molecules/fields";
import type { ChatDetail } from "@/lib/api/generated";
import { traceLink } from "../monitoring/links";
import { ms } from "../monitoring/shared";
import {
  defaults,
  displayJSON,
  line,
  record,
  type Line,
  type Options,
  type Payload,
  type Role,
} from "./model";
import { canStream } from "./request";
import type { Targets } from "./targets";
import type { UpdateOptions } from "./files";

const tabs = ["Settings", "Messages", "Request", "Response"] as const;
export type Tab = (typeof tabs)[number];

export function Metrics({
  value,
  details = false,
}: {
  value: ChatDetail;
  details?: boolean;
}) {
  const usage = record(value.response?.usage);
  const http = value.http_status ? "HTTP " + value.http_status : "";
  const rows = [
    [
      "Status",
      value.status === "completed" && http
        ? http
        : [value.status, http].filter(Boolean).join(" · "),
    ],
    ["Duration", value.duration_ms !== null ? ms(value.duration_ms) : null],
    [
      "First token",
      value.first_token_ms !== null ? ms(value.first_token_ms) : null,
    ],
    ["Tokens", usage.total_tokens],
    ...(details
      ? [
          ["Input", usage.prompt_tokens],
          ["Output", usage.completion_tokens],
          ["Web searches", value.response?.web_search_calls],
          [
            "Finish reason",
            Array.isArray(value.response?.choices)
              ? value.response.choices[0]?.finish_reason
              : null,
          ],
          ["Model", value.response?.model],
          ["Request ID", value.request_id],
        ]
      : []),
  ];
  return (
    <div className={details ? "pg-metrics pg-metrics-detail" : "pg-metrics"}>
      {rows.map(([k, v]) =>
        typeof v === "number" || typeof v === "string" ? (
          <span key={String(k)} data-metric={k}>
            <span>{String(k)}</span>{" "}
            {typeof v === "number" ? v.toLocaleString() : v}
          </span>
        ) : null,
      )}
      <ExecutionCost title={"Turn " + value.number} trace={value.trace_id} />
      {details && (
        <CostSummary
          inline
          title="Conversation"
          filters={{
            chat_id: value.chat.id,
            period: "custom",
            ...defaultRange(),
          }}
        />
      )}
      {value.trace_id && (
        <Link href={traceLink(value.trace_id)}>
          View trace <Icon icon={ArrowUpRight} />
        </Link>
      )}
    </div>
  );
}

type SettingsProps = {
  opts: Options;
  update: UpdateOptions;
  targets: Targets;
  busy: boolean;
};
function Settings({ opts, update, targets, busy }: SettingsProps) {
  const { variants, capabilities } = targets;
  const supports = (key: string) =>
    !targets.ready || variants.some((v) => v.parameters.includes(key));
  const fields = [
    [
      "tokens",
      "Output limit",
      "max_completion_tokens",
      1,
      capabilities?.max_output_tokens,
      1,
    ],
    ["temperature", "Temperature", "temperature", 0, 2, "any"],
    ["topP", "Top P", "top_p", 0, 1, "any"],
    ["seed", "Seed", "seed", undefined, undefined, 1],
  ] as const;
  const levels = [
    ...new Set(variants.flatMap((v) => v.reasoning_efforts ?? [])),
  ];
  const stream = canStream(opts, targets);
  return (
    <div className="pg-settings">
      <div className="pg-settings-heading">
        <h3>Generation</h3>
        <Button
          variant="quiet"
          disabled={busy}
          onClick={() =>
            update({
              temperature: "",
              topP: "",
              tokens: "",
              seed: "",
              task: "",
              routing: "",
              effort: "",
              extra: "",
              stream: defaults.stream,
              search: false,
            })
          }
        >
          <Icon icon={RotateCcw} />
          Reset
        </Button>
      </div>
      <Label className="pg-toggle">
        <Input
          type="checkbox"
          checked={stream && opts.stream}
          disabled={busy || !stream}
          onChange={(e) => update({ stream: e.target.checked })}
        />
        Stream response
      </Label>
      {!stream && (
        <small>Streaming is unavailable for this target or format.</small>
      )}
      <div className="pg-pair">
        {fields
          .filter(([key, , cap]) => supports(cap) || opts[key])
          .map(([key, label, cap, min, max, step]) => (
            <Field key={key} label={label}>
              {(props) => (
                <Input
                  {...props}
                  type="number"
                  min={min}
                  max={max}
                  step={step}
                  placeholder={
                    supports(cap)
                      ? key === "tokens" && max
                        ? "Up to " + max
                        : "Default"
                      : "Unavailable"
                  }
                  value={opts[key]}
                  disabled={busy || (!opts[key] && !supports(cap))}
                  onChange={(e) => update({ [key]: e.target.value })}
                />
              )}
            </Field>
          ))}
      </div>
      {(supports("reasoning_effort") || opts.effort) && (
        <Field label="Reasoning effort">
          {(props) =>
            levels.length ? (
              <Select
                {...props}
                disabled={busy}
                value={opts.effort}
                onChange={(e) => update({ effort: e.target.value })}
              >
                <option value="">Default</option>
                {opts.effort && !levels.includes(opts.effort) && (
                  <option disabled value={opts.effort}>
                    {opts.effort} · Unavailable
                  </option>
                )}
                {levels.map((level) => (
                  <option key={level}>{level}</option>
                ))}
              </Select>
            ) : (
              <Input
                {...props}
                autoComplete="off"
                placeholder="Default"
                disabled={busy || !targets.ready}
                value={opts.effort}
                onChange={(e) => update({ effort: e.target.value })}
              />
            )
          }
        </Field>
      )}
      {(targets.target.startsWith("route/") || opts.task || opts.routing) && (
        <>
          <h3>Routing</h3>
          <Field label="Task ID">
            {(props) => (
              <Input
                {...props}
                value={opts.task}
                maxLength={96}
                placeholder="Optional exact task name"
                autoComplete="off"
                disabled={busy}
                onChange={(e) => update({ task: e.target.value })}
              />
            )}
          </Field>
          {(supports("routing_task") || opts.routing) && (
            <Field
              label="Routing task"
              hint="Sent to the decision model in place of the latest user message."
            >
              {(props) => (
                <Textarea
                  {...props}
                  rows={3}
                  disabled={busy}
                  value={opts.routing}
                  maxLength={2048}
                  onChange={(e) => update({ routing: e.target.value })}
                />
              )}
            </Field>
          )}
        </>
      )}
      <details className="pg-advanced">
        <summary>Advanced JSON options</summary>
        <Field
          label="Additional fields"
          hint="Set a response schema, stop sequences, penalties or route limits. Check the request before sending."
        >
          {(props) => (
            <Textarea
              {...props}
              rows={6}
              className="pg-mono"
              spellCheck={false}
              placeholder={
                '{\n  "response_format": {\n    "type": "json_object"\n  }\n}'
              }
              disabled={busy}
              value={opts.extra}
              onChange={(e) => update({ extra: e.target.value })}
            />
          )}
        </Field>
      </details>
    </div>
  );
}

type MessagesProps = {
  lines: Line[];
  change: (next: Line[]) => void;
  focus?: string;
  busy: boolean;
};
function Messages({ lines, change, focus, busy }: MessagesProps) {
  const [role, setRole] = useState<Role>("system");
  const [active, select] = useState(focus);
  useEffect(() => select(focus), [focus]);
  useEffect(() => {
    if (active) document.getElementById("pg-edit-" + active)?.focus();
  }, [active]);
  function move(index: number, offset: number) {
    const next = lines.slice();
    next.splice(index + offset, 0, ...next.splice(index, 1));
    change(next);
  }
  function edit(item: Line, patch: Partial<Line>) {
    change(
      lines.map((m) =>
        m.id === item.id ? { ...item, ...patch, originalParts: undefined } : m,
      ),
    );
  }
  const roles = (
    <>
      <option value="system">System</option>
      <option value="developer">Developer</option>
      <option value="user">User</option>
      <option value="assistant">Assistant</option>
    </>
  );
  return (
    <div className="pg-editor">
      <h3>Conversation context</h3>
      <small>
        Reorder or edit the messages for the next request. Saved turns stay
        unchanged. Empty messages are skipped.
      </small>
      {lines.map((m, i) => (
        <div key={m.id} className="pg-line-editor">
          <div className="pg-editor-tools">
            <Select
              aria-label={"Role for message " + (i + 1)}
              value={m.role}
              disabled={busy || !!m.parts?.length}
              onChange={(e) => edit(m, { role: e.target.value as Role })}
            >
              {roles}
            </Select>
            <IconButton
              variant="quiet"
              label={"Move message " + (i + 1) + " up"}
              icon={ArrowUp}
              disabled={busy || i === 0}
              onClick={() => move(i, -1)}
            />
            <IconButton
              variant="quiet"
              label={"Move message " + (i + 1) + " down"}
              icon={ArrowDown}
              disabled={busy || i === lines.length - 1}
              onClick={() => move(i, 1)}
            />
            <IconButton
              variant="quiet"
              label={"Remove message " + (i + 1)}
              icon={Trash2}
              disabled={busy}
              onClick={() => change(lines.filter((n) => n !== m))}
            />
          </div>
          {m.partial && (
            <small>
              Partial reply. Edit to include it in your next request.
            </small>
          )}
          <Textarea
            id={"pg-edit-" + m.id}
            aria-label={"Message " + (i + 1)}
            placeholder="Enter message content"
            value={m.text}
            rows={4}
            disabled={busy}
            onChange={(e) => edit(m, { text: e.target.value, partial: false })}
          />
          {m.parts?.map((p, j) => (
            <small key={j}>
              {p.file?.filename || p.type}
              <IconButton
                label={"Remove " + (p.file?.filename || p.type)}
                icon={X}
                variant="quiet"
                disabled={busy}
                onClick={() =>
                  edit(m, { parts: m.parts?.filter((_, n) => j !== n) })
                }
              />
            </small>
          ))}
        </div>
      ))}
      <div className="pg-editor-tools">
        <Select
          aria-label="New message role"
          disabled={busy}
          value={role}
          onChange={(e) => setRole(e.target.value as Role)}
        >
          {roles}
        </Select>
        <Button
          disabled={busy}
          onClick={() => {
            const m = line(role, "");
            change(
              role === "system" || role === "developer"
                ? [m, ...lines]
                : [...lines, m],
            );
            select(m.id);
          }}
        >
          <Icon icon={Plus} />
          Add message
        </Button>
      </div>
    </div>
  );
}

export function JsonView({ title, value }: { title: string; value: Payload }) {
  return (
    <section className="pg-json">
      <div>
        <strong>{title}</strong>
        <CopyButton
          value={() => JSON.stringify(value, null, 2)}
          label={"Copy " + title.toLowerCase()}
        />
      </div>
      <pre tabIndex={0}>{displayJSON(value)}</pre>
    </section>
  );
}

type InspectorProps = MessagesProps &
  SettingsProps & {
    tab: Tab;
    select: (tab: Tab) => void;
    close: () => void;
    value: ChatDetail | null;
    request?: Payload;
    error: string;
    validation: Payload | null;
    validate: () => void;
    checking: boolean;
    raw: string | null;
    setRaw: (value: string | null) => void;
    canValidate: boolean;
  };
function Frame({
  children,
  close,
}: {
  children: ReactNode;
  close: () => void;
}) {
  const [small, setSmall] = useState(
    () => matchMedia("(max-width: 1100px)").matches,
  );
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const media = matchMedia("(max-width: 1100px)");
    function changed() {
      setSmall(media.matches);
    }
    media.addEventListener("change", changed);
    return () => media.removeEventListener("change", changed);
  }, []);
  useEffect(() => {
    if (small) ref.current?.showModal();
  }, [small]);
  if (small)
    return (
      <dialog
        aria-label="Playground inspector"
        ref={ref}
        className="pg-inspector pg-sheet"
        onCancel={close}
      >
        {children}
      </dialog>
    );
  return (
    <section className="pg-inspector" aria-label="Playground inspector">
      {children}
    </section>
  );
}
export function Inspector(props: InspectorProps) {
  const {
    tab,
    select,
    close,
    value,
    request,
    validation,
    validate,
    checking,
    raw,
    setRaw,
    error,
    canValidate,
  } = props;
  return (
    <Frame close={close}>
      <div className="pg-tabs">
        {tabs.map((name) => (
          <Button
            key={name}
            aria-pressed={name === tab}
            variant="quiet"
            onClick={() => select(name)}
          >
            {name}
          </Button>
        ))}
        <IconButton
          variant="quiet"
          icon={X}
          label="Close inspector"
          onClick={close}
        />
      </div>
      <div className="pg-inside" key={tab}>
        {(tab === "Settings" || tab === "Messages") && raw !== null ? (
          <p>
            JSON mode is active.{" "}
            <Button onClick={() => select("Request")}>Edit request</Button>
          </p>
        ) : null}
        {tab === "Settings" && raw === null && <Settings {...props} />}
        {tab === "Messages" && raw === null && <Messages {...props} />}
        {tab === "Request" && (
          <>
            <h3>POST /v1/chat/completions</h3>
            <small>
              The selected token’s permissions and limits apply. Copy includes
              inline files.
            </small>
            {raw !== null ? (
              <Field
                label="Request JSON"
                hint="Select the target in the toolbar. Omit model or use that same target."
              >
                {(fields) => (
                  <Textarea
                    {...fields}
                    className="pg-mono"
                    rows={14}
                    spellCheck={false}
                    value={raw}
                    disabled={props.busy}
                    onChange={(e) => setRaw(e.target.value)}
                  />
                )}
              </Field>
            ) : (
              request && <JsonView title="Next request" value={request} />
            )}
            {error && <p role="alert">{error}</p>}
            <div className="pg-editor-tools">
              <Button
                disabled={props.busy}
                onClick={() =>
                  setRaw(
                    raw !== null
                      ? null
                      : JSON.stringify(request ?? { messages: [] }, null, 2),
                  )
                }
              >
                {raw !== null ? "Back to composer" : "Edit JSON"}
              </Button>
              <Button disabled={!canValidate || checking} onClick={validate}>
                <Icon icon={CheckCheck} />
                {checking ? "Checking…" : "Validate"}
              </Button>
            </div>
            <small>
              Validate checks request compatibility without running inference.
              Send from the composer.
            </small>
            {validation && <JsonView title="Validation" value={validation} />}
          </>
        )}
        {tab === "Response" &&
          (value ? (
            <>
              <Metrics value={value} details />
              {value.response && (
                <JsonView title="Response" value={value.response} />
              )}
              <JsonView title="Sent request" value={value.request} />
            </>
          ) : (
            <p role="status">
              Send a message to see the response, token usage and timing.
            </p>
          ))}
      </div>
    </Frame>
  );
}
