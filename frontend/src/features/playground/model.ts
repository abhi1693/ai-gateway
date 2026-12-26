import { numericText } from "@/lib/field-value";
import type { ChatDetail } from "@/lib/api/generated";
import { newKey } from "./inference";
import { artifacts } from "../media/result";
import {
  fileSize,
  type ImageSettings,
  type VideoSettings,
} from "../media/formats";

export type Role = "user" | "assistant" | "system" | "developer";
export type Part = {
  type: string;
  file?: { filename: string; file_data: string };
  text?: string;
};
export type Line = {
  id: string;
  role: Role;
  text: string;
  citedText?: string;
  parts?: Part[];
  originalParts?: Part[];
  name?: string;
  attachments?: string[];
  partial?: boolean;
  model?: string;
  files?: ReturnType<typeof artifacts>;
};
export type Payload = Record<string, unknown>;
export type Options = {
  responses: boolean;
  background: boolean;
  schema: string | null;
  stream: boolean;
  search: boolean;
  searchEngine?: "provider" | "searxng";
  output: string;
  voice: string;
  image: ImageSettings;
  video: VideoSettings;
  effort: string;
  tokens: string;
  temperature: string;
  topP: string;
  seed: string;
  task: string;
  routing: string;
  extra: string;
};
export const defaults: Options = {
  responses: false,
  background: false,
  schema: null,
  stream: true,
  search: false,
  output: "auto",
  voice: "alloy",
  image: {},
  video: {},
  effort: "",
  tokens: "",
  temperature: "",
  topP: "",
  seed: "",
  task: "",
  routing: "",
  extra: "",
};
export function line(role: Role, text: string, parts?: Part[]): Line {
  return { id: newKey(), role, text, parts };
}
export function record(value: unknown): Payload {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Payload)
    : {};
}
export const str = (value: unknown) => (typeof value === "string" ? value : "");
function toWire(m: Line) {
  const textParts = m.text ? [{ type: "text", text: m.text }] : [];
  return {
    role: m.role,
    ...(m.name ? { name: m.name } : {}),
    // A JSON request may interleave instructions with images. Preserve their
    // exact order until the user edits this message.
    content:
      m.originalParts ??
      (m.parts?.length ? [...textParts, ...m.parts] : m.text),
  };
}
function transcriptAttachments(items: unknown) {
  if (!Array.isArray(items)) return undefined;
  const offset = record(items[0]).purpose === "source" ? 0 : 1;
  return items
    .map((item, index) => {
      const file = record(item);
      return [
        attachmentLabel(file.purpose, index + offset),
        str(file.filename),
        typeof file.bytes === "number" ? fileSize(file.bytes) : "",
        file.preserve_unmasked ? "Unmasked pixels preserved" : "",
      ]
        .filter(Boolean)
        .join(" · ");
    })
    .filter(Boolean);
}

export function toLines(messages: unknown, visibleOnly = false): Line[] {
  if (!Array.isArray(messages)) return [];
  return messages.flatMap((m) => {
    if (
      !m ||
      !(
        visibleOnly
          ? ["user", "assistant"]
          : ["user", "assistant", "system", "developer"]
      ).includes(m.role)
    )
      return [];
    // The optimistic preview can contain unvalidated, user-edited JSON.
    // Never pass arbitrary objects from a draft to the React renderer.
    const parts: Part[] =
      !visibleOnly && Array.isArray(m.content)
        ? m.content.filter(
            (part: Part | null) =>
              typeof part?.type === "string" &&
              (!part.file || typeof part.file.filename === "string"),
          )
        : [];
    const text = parts.length
      ? parts
          .filter((p) => p.type === "text")
          .map((p) => str(p.text))
          .join("\n")
      : str(m.content);
    const attachments = visibleOnly
      ? transcriptAttachments(m.attachments)
      : undefined;
    if (visibleOnly && !text && !attachments?.length) return [];
    return [
      {
        ...line(
          m.role,
          text,
          parts.filter((p) => p.type !== "text"),
        ),
        originalParts: parts.length ? parts : undefined,
        name: str(m.name),
        attachments,
      },
    ];
  });
}
// Only render citation links. Keep the original answer intact for follow-ups.
function withCitations(text: string, annotations: unknown[]) {
  const points = Array.from(text);
  const links = new Map<number, string[]>();
  for (const annotation of annotations) {
    const { end_index: end, url } = record(record(annotation).url_citation);
    if (
      typeof end !== "number" ||
      !Number.isInteger(end) ||
      end < 1 ||
      end > points.length ||
      typeof url !== "string" ||
      !URL.canParse(url)
    )
      continue;
    const source = new URL(url);
    if (
      !["https:", "http:"].includes(source.protocol) ||
      source.username ||
      source.password
    )
      continue;
    const href = source.href.replaceAll("(", "%28").replaceAll(")", "%29");
    const list = links.get(end) ?? [];
    list.push(" [" + source.hostname + "](" + href + ")");
    links.set(end, list);
  }
  for (const [end, items] of links) points[end - 1] += items.join("");
  return points.join("");
}

export function responseLine(data: Payload | null, id: string) {
  if (Array.isArray(data?.output)) {
    const text = data.output
      .map(record)
      .flatMap(({ type, content }) =>
        type === "message" && Array.isArray(content) ? content : [],
      )
      .map(record)
      .map(({ text, refusal }) => str(text) || str(refusal))
      .filter(Boolean)
      .join("\n");
    if (!text) return;
    return {
      ...line("assistant", text),
      model: str(data.model),
      files: [],
      citedText: undefined,
    };
  }
  if (!data || !Array.isArray(data.choices)) return;
  const msg = record(data.choices[0]?.message);
  const text =
    str(msg.content) || str(msg.refusal) || str(record(msg.audio).transcript);
  const files = artifacts(id, msg);
  if (!text && !files.length) return;
  const citedText =
    data.web_search_provider === "openai" && Array.isArray(msg.annotations)
      ? withCitations(text, msg.annotations)
      : undefined;
  return {
    ...line("assistant", text),
    citedText,
    model: str(data.model),
    files,
  };
}
export function resultLines(d: ChatDetail) {
  const sent = toLines(d.request.input ?? d.request.messages);
  const answer = responseLine(d.response, d.chat.id);
  return answer
    ? [...sent, { ...answer, partial: d.status !== "completed" }]
    : sent;
}
export function savedOptions(body: Payload): Options {
  if (Array.isArray(body.input)) {
    const format = record(record(body.text).format);
    return {
      ...defaults,
      responses: true,
      background: !!body.background,
      stream: !!body.stream,
      tokens: numericText(body.max_output_tokens),
      temperature: numericText(body.temperature),
      topP: numericText(body.top_p),
      effort: str(record(body.reasoning).effort),
      schema: format.schema ? JSON.stringify(format.schema, null, 2) : null,
    };
  }
  const {
    model,
    messages,
    stream,
    stream_options,
    temperature,
    seed,
    max_tokens,
    max_completion_tokens,
    top_p,
    web_search_options,
    reasoning_effort,
    task_id,
    routing_task,
    audio,
    video,
    image,
    output_file,
    modalities,
    ...other
  } = body;
  const modes = Array.isArray(modalities) ? modalities : [];
  const output =
    str(record(output_file).format) ||
    str(record(audio).format) ||
    ["image", "video", "text"].find((item) => modes.includes(item)) ||
    "auto";
  const { action, mask, preserve_unmasked, ...imageOptions } = record(image);
  return {
    ...defaults,
    stream: !!stream,
    search: !!web_search_options,
    searchEngine:
      record(web_search_options).provider === "searxng"
        ? "searxng"
        : "provider",

    temperature: numericText(temperature),
    topP: numericText(top_p),
    seed: numericText(seed),
    tokens: numericText(max_completion_tokens ?? max_tokens),
    effort: str(reasoning_effort),
    task: str(task_id),
    routing: str(routing_task),
    output,
    voice: str(record(audio).voice) || "alloy",
    video: record(video),
    image: imageOptions as ImageSettings,
    extra: Object.keys(other).length ? JSON.stringify(other, null, 2) : "",
  };
}

const optional = new Set([
  "response_format",
  "validation_schema",
  "stop",
  "presence_penalty",
  "frequency_penalty",
  "max_calls",
  "deadline_ms",
  "max_tokens_per_call",
  "max_total_tokens",
  "max_searches",
  "max_web_operations",
  "include_input",
]);
function advanced(value: string): Payload {
  if (!value.trim()) return {};
  let obj;
  try {
    obj = JSON.parse(value);
  } catch {
    throw new Error("Check the advanced options JSON.");
  }
  if (!obj || typeof obj !== "object" || Array.isArray(obj))
    throw new Error("Enter an object for advanced options.");
  for (const key of Object.keys(obj))
    if (!optional.has(key))
      throw new Error("Unsupported advanced field: " + key);
  return obj;
}

export function buildRequest(
  target: string,
  messages: Line[],
  opts: Options,
  stream: boolean,
  media: Payload = {},
) {
  const searchOptions =
    opts.searchEngine === "searxng" ? { provider: "searxng" } : {};
  return {
    model: target.trim(),
    messages: messages
      .filter((m) => !m.partial && (m.text.trim() || m.parts?.length))
      .map(toWire),
    ...media,
    ...(stream
      ? { stream: true, stream_options: { include_usage: true } }
      : {}),
    ...(opts.search
      ? {
          web_search_options: searchOptions,
        }
      : {}),
    ...(opts.effort ? { reasoning_effort: opts.effort } : {}),
    ...(opts.temperature !== ""
      ? { temperature: Number(opts.temperature) }
      : {}),
    ...(opts.topP !== "" ? { top_p: Number(opts.topP) } : {}),
    ...(opts.seed !== "" ? { seed: Number(opts.seed) } : {}),
    ...(opts.tokens ? { max_completion_tokens: Number(opts.tokens) } : {}),
    ...(opts.task.trim() ? { task_id: opts.task.trim() } : {}),
    ...(opts.routing.trim() ? { routing_task: opts.routing.trim() } : {}),
    ...advanced(opts.extra),
  };
}

export function regenerate(
  previous: Payload,
  next: Payload,
  settingsChanged: boolean,
): Payload {
  if (!settingsChanged) return { ...previous, model: next.model };
  // Reuse the submitted input (including the original order of multipart
  // content). Only the parameters edited for this run should change.
  const request: Payload = {
    ...next,
    [next.input ? "input" : "messages"]: previous.input ?? previous.messages,
  };
  if (previous.image) {
    const { action, mask, preserve_unmasked } = record(previous.image);
    request.image = { action, mask, preserve_unmasked, ...record(next.image) };
  }
  if (previous.output_file) request.output_file = previous.output_file;
  return request;
}

export function displayJSON(data: unknown) {
  return JSON.stringify(
    data,
    (key, value) => {
      if (
        typeof value === "string" &&
        (["file_data", "b64_json", "data", "mask"].includes(key) ||
          value.startsWith("data:"))
      )
        return (
          "[inline file · " + value.length.toLocaleString() + " characters]"
        );
      return value;
    },
    2,
  );
}

export function messageProblem(payload: unknown) {
  const data = record(payload),
    err = record(data.error);
  if (err.code === "cost_unbounded" && !err.cost_reason)
    return "Your budget blocked this request because the maximum cost is unknown. Choose a model with current prices and a fixed output limit.";
  return (
    str(data.detail) ||
    str(err.message) ||
    str(data.message) ||
    str(err.code) ||
    str(data.error)
  );
}

export function chatURL(id: string, number?: number) {
  return "/playground?chat=" + id + (number ? "&turn=" + number : "");
}

function attachmentLabel(purpose: unknown, position: number) {
  if (purpose === "source") return "Source";
  if (purpose === "mask") return "Edit mask";
  if (purpose === "reference") return "Reference " + position;
  return "";
}
