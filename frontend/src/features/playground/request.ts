import type { ChatDetail } from "@/lib/api/generated";
import { buildRequest, type Line, type Options, type Payload } from "./model";
import type { Targets } from "./targets";
import type { useInputs } from "./files/inputs";

// A repeated Send can address the step currently on screen. A new follow-up
// must still include the assistant response, even if an earlier turn used
// the same words. Compare controls separately to preserve schema key order.
export function repeatsTurn(value: ChatDetail, next: Payload) {
  const { messages, ...settings } = value.request;
  const { messages: outgoing, ...controls } = next;
  if (
    !Array.isArray(messages) ||
    !Array.isArray(outgoing) ||
    outgoing.length !== messages.length + 2 ||
    messages.at(-1)?.role !== "user" ||
    messages.at(-1).name ||
    messages.at(-1).content !== outgoing.at(-1)?.content ||
    typeof outgoing.at(-1)?.content !== "string"
  )
    return false;
  return (
    Object.keys(settings).length === Object.keys(controls).length &&
    Object.keys(settings).every(
      (key) => JSON.stringify(settings[key]) === JSON.stringify(controls[key]),
    )
  );
}

export function canStream(opts: Options, targets: Targets) {
  return (
    !(opts.responses && opts.background) &&
    (opts.output === "auto" || opts.output === "text") &&
    (!targets.ready ||
      targets.variants.some((v) => v.parameters.includes("stream")))
  );
}

function rawPayload(raw: string, target: string): Payload {
  let data;
  try {
    data = JSON.parse(raw);
  } catch {
    throw new Error("Enter valid Chat Completions JSON.");
  }
  if (
    !data ||
    typeof data !== "object" ||
    !Array.isArray(data.messages) ||
    !data.messages.length
  )
    throw new Error("Include a nonempty messages array.");
  if (data.model !== undefined && data.model !== target.trim())
    throw new Error("Use the selected target or remove model from the JSON.");
  if ("provider" in data)
    throw new Error(
      "Choose an alias or provider model in the target selector.",
    );
  return { ...data, model: target.trim() };
}

function numericSettingsError(opts: Options, maxTokens: number) {
  if (
    opts.tokens &&
    (!Number.isSafeInteger(+opts.tokens) ||
      +opts.tokens < 1 ||
      +opts.tokens > maxTokens)
  )
    return "Check the output limit in Settings.";
  if (opts.seed && !Number.isSafeInteger(+opts.seed))
    return "Seed must be an integer.";
  if (opts.temperature && !(+opts.temperature >= 0 && +opts.temperature <= 2))
    return "Temperature must be between 0 and 2.";
  if (opts.topP && !(+opts.topP >= 0 && +opts.topP <= 1))
    return "Top P must be between 0 and 1.";
  return "";
}

// Image inputs and modalities are checked together by the media controls.
const envelope = new Set([
  "model",
  "messages",
  "stream_options",
  "image",
  "modalities",
]);
function settingsError(targets: Targets, req: Payload, opts: Options) {
  const { variants, capabilities } = targets;
  const error = numericSettingsError(
    opts,
    capabilities?.max_output_tokens ?? Infinity,
  );
  if (error) return error;
  if (req.stream && req.include_input)
    return "Turn off streaming to include input messages in the response.";
  if (!variants.length) return "";
  const keys = Object.keys(req).filter((k) => !envelope.has(k));
  const conflicts = keys.filter(
    (k) => !variants.some((v) => v.parameters.includes(k)),
  );
  if (conflicts.length)
    return (
      "Unsupported settings for this target: " +
      conflicts.join(", ") +
      ". Update or reset Settings."
    );
  const candidates = variants.filter((v) =>
    keys.every((k) => v.parameters.includes(k)),
  );
  if (!candidates.length)
    return "No single model supports these settings together. Change the settings or choose another target.";
  if (
    opts.effort &&
    candidates.every(
      (v) => v.reasoning_efforts && !v.reasoning_efforts.includes(opts.effort),
    )
  )
    return "Select a supported reasoning effort in Settings.";
  return "";
}

function responsesRequest(request: Payload, opts: Options): Payload {
  const {
    model,
    messages,
    max_completion_tokens,
    reasoning_effort,
    temperature,
    top_p,
    stream,
  } = request;
  if (
    !Array.isArray(messages) ||
    messages.some((m) => typeof m.content !== "string" || m.name)
  )
    throw new Error(
      "Responses mode supports text messages. Remove attachments and message names or switch to Chat Completions.",
    );
  let schema;
  if (opts.schema !== null) {
    try {
      schema = JSON.parse(opts.schema);
    } catch {
      throw new Error("Enter valid JSON for the output schema in Settings.");
    }
    if (!schema || typeof schema !== "object" || Array.isArray(schema))
      throw new Error("Enter a JSON schema object in Settings.");
  }
  function requestMode() {
    if (opts.background) return { background: true };
    return stream ? { stream: true } : {};
  }
  return {
    model,
    input: messages,
    ...(max_completion_tokens
      ? { max_output_tokens: max_completion_tokens }
      : {}),
    ...(reasoning_effort ? { reasoning: { effort: reasoning_effort } } : {}),
    ...(temperature !== undefined ? { temperature } : {}),
    ...(top_p !== undefined ? { top_p } : {}),
    ...(schema
      ? {
          text: {
            format: {
              type: "json_schema",
              name: "answer",
              strict: true,
              schema,
            },
          },
        }
      : {}),
    ...requestMode(),
  };
}

export function outgoing(
  targets: Targets,
  context: Line[],
  draft: string,
  opts: Options,
  inputs: ReturnType<typeof useInputs>,
  raw: string | null,
): { request?: Payload; issue: string } {
  try {
    if (raw !== null)
      return { request: rawPayload(raw, targets.target), issue: "" };
    const all = [
      ...context,
      { id: "draft", role: "user" as const, text: draft, parts: inputs.parts },
    ];
    const controls = opts.responses
      ? { ...opts, seed: "", task: "", routing: "", search: false, extra: "" }
      : opts;
    const request = buildRequest(
      targets.target,
      all,
      !opts.responses && inputs.useSearxng
        ? { ...opts, search: true, searchEngine: "searxng" }
        : controls,
      opts.stream && canStream(opts, targets),
      opts.responses ? {} : inputs.settings,
    );
    if (opts.responses) {
      const payload = responsesRequest(request, opts);
      const issue = settingsError(
        targets,
        opts.schema ? { ...request, response_format: true } : request,
        controls,
      );
      return { request: payload, issue };
    }
    const issue =
      inputs.requiresPrompt && request.messages.length > 1
        ? "This format takes one prompt. Remove the extra messages or start a new chat."
        : settingsError(targets, request, opts);
    return { request, issue };
  } catch (e) {
    return { issue: (e as Error).message };
  }
}
