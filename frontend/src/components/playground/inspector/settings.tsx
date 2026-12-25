import { Disclosure } from "@/ui/molecules/disclosure";
import { RotateCcw } from "lucide-react";
import { Button, Icon, Input, Textarea } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Checkbox, Field } from "@/ui/molecules/fields";
import { defaults } from "@/components/playground/model";
import { canStream } from "@/components/playground/request";
import type { SettingsProps } from "./options";

export function Settings({
  opts,
  update,
  targets,
  busy,
}: Readonly<SettingsProps>) {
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
              responses: false,
              background: false,
              schema: null,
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
              searchEngine: "provider",
            })
          }
        >
          <Icon icon={RotateCcw} />
          Reset
        </Button>
      </div>
      {(opts.output === "auto" || opts.output === "text") && (
        <Field label="API">
          {(props) => (
            <Select
              {...props}
              disabled={busy}
              value={opts.responses ? "responses" : "chat"}
              onChange={(e) =>
                update({ responses: e.target.value === "responses" })
              }
            >
              <option value="chat">Chat Completions</option>
              <option value="responses">Responses</option>
            </Select>
          )}
        </Field>
      )}
      {opts.responses && (
        <ResponseControls
          opts={opts}
          update={update}
          busy={busy}
          supportsFormat={supports("response_format")}
        />
      )}
      {!(opts.responses && opts.background) && (
        <>
          <Checkbox
            className="pg-toggle"
            checked={stream && opts.stream}
            disabled={busy || !stream}
            onChange={(e) => update({ stream: e.target.checked })}
          >
            Stream response
          </Checkbox>
          {!stream && (
            <small>Streaming is unavailable for this target or format.</small>
          )}
        </>
      )}
      <div className="pg-pair">
        {fields
          .filter(
            ([key, , cap]) =>
              !(opts.responses && key === "seed") &&
              (supports(cap) || opts[key]),
          )
          .map(([key, label, cap, min, max, step]) => (
            <Field key={key} label={label}>
              {(props) => {
                function settingHint() {
                  if (supports(cap))
                    return key === "tokens" && max ? "Up to " + max : "Default";
                  return "Unavailable";
                }
                return (
                  <Input
                    {...props}
                    type="number"
                    min={min}
                    max={max}
                    step={step}
                    placeholder={settingHint()}
                    value={opts[key]}
                    disabled={busy || (!opts[key] && !supports(cap))}
                    onChange={(e) => update({ [key]: e.target.value })}
                  />
                );
              }}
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
      {!opts.responses && (targets.isAlias || opts.task || opts.routing) && (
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
      {!opts.responses && (
        <Disclosure className="pg-advanced" summary="Advanced JSON options">
          <Field
            label="Additional fields"
            hint="Set a response schema, stop sequences, penalties or alias limits. Check the request before sending."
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
        </Disclosure>
      )}
    </div>
  );
}

const exampleSchema = JSON.stringify(
  {
    type: "object",
    properties: { answer: { type: "string" } },
    required: ["answer"],
    additionalProperties: false,
  },
  null,
  2,
);

function ResponseControls({
  opts,
  update,
  busy,
  supportsFormat,
}: Omit<SettingsProps, "targets"> & { supportsFormat: boolean }) {
  return (
    <>
      <Checkbox
        className="pg-toggle"
        checked={opts.background}
        disabled={busy}
        onChange={(e) => update({ background: e.target.checked })}
      >
        Run in background
      </Checkbox>
      {opts.background && (
        <small>
          You can leave and reopen this chat. The gateway stores the job and its
          result.
        </small>
      )}
      {(supportsFormat || opts.schema !== null) && (
        <>
          <Field label="Response format">
            {(props) => (
              <Select
                {...props}
                disabled={busy}
                value={opts.schema !== null ? "schema" : "text"}
                onChange={(e) =>
                  update({
                    schema: e.target.value === "text" ? null : exampleSchema,
                  })
                }
              >
                <option value="text">Text</option>
                <option value="schema">JSON schema</option>
              </Select>
            )}
          </Field>
          {opts.schema !== null && (
            <Field
              label="Output schema"
              hint="Strict JSON schema. Edit the example to match your expected output."
            >
              {(props) => (
                <Textarea
                  {...props}
                  className="pg-mono"
                  rows={8}
                  disabled={busy}
                  spellCheck={false}
                  value={opts.schema ?? ""}
                  onChange={(e) => update({ schema: e.target.value })}
                />
              )}
            </Field>
          )}
        </>
      )}
    </>
  );
}
