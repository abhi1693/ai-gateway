import { getSendPlaygroundChatUrl, type SendChat } from "@/lib/api/generated";
import { workspaceFetch } from "@/lib/api/request";
import { messageProblem, record, type Payload } from "./model";

const invalidStream =
  "Could not read the response stream. Check the saved turn before retrying.";

function readEvent(data: string): Payload {
  let event: unknown;
  try {
    event = JSON.parse(data);
  } catch {
    throw new Error(invalidStream);
  }
  if (!event || typeof event !== "object" || Array.isArray(event))
    throw new Error(invalidStream);
  return record(event);
}

function deltaText(value: unknown) {
  if (typeof value !== "string") throw new Error(invalidStream);
  return value;
}

function eventText(data: string) {
  const event = readEvent(data);
  if (event.error)
    throw new Error(messageProblem(event) || "The stream ended early.");
  if (
    event.type === "response.output_text.delta" ||
    event.type === "response.refusal.delta"
  ) {
    return deltaText(event.delta);
  }
  if (!Array.isArray(event.choices)) return "";
  const first = event.choices.find((choice) => choice?.index === 0);
  const delta = record(first?.delta);
  return deltaText(delta.content ?? "") || deltaText(delta.refusal ?? "");
}

function streamChunk(buffer: string) {
  // Events can straddle network reads, even in the middle of the data prefix.
  const end = buffer.lastIndexOf("\n") + 1;
  let text = "",
    done = false;
  for (const line of buffer.slice(0, end).split("\n")) {
    if (!line.startsWith("data:")) continue;
    const data = line.slice(5).trim();
    if (data === "[DONE]") done = true;
    else text += eventText(data);
  }
  return { tail: buffer.slice(end), text, done };
}

async function consume(res: Response, update: (text: string) => void) {
  if (!res.body)
    throw new Error("This browser could not open the response stream.");
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let tail = "",
    text = "",
    done = false;
  try {
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) break;
      const next = streamChunk(tail + chunk.value);
      tail = next.tail;
      done ||= next.done;
      if (next.text) {
        text += next.text;
        update(text);
      }
    }
    if (!done)
      throw new Error(
        "The response ended early. Check the saved turn before retrying.",
      );
  } finally {
    reader.releaseLock();
  }
}

// Orval provides the contract, URL and JSON history hooks. The mutator for a
// stream must retain HTTP status/headers and read bytes before the body ends.
export async function send(
  body: SendChat,
  options: RequestInit,
  signal: AbortSignal,
  accepted: (id: string) => void,
  update: (text: string) => void,
) {
  const headers = new Headers(options.headers);
  headers.set("Content-Type", "application/json");
  // The post-send read includes the response, attachments, timings and trace.
  if (!body.validate_only) headers.set("Prefer", "return=minimal");
  const res = await workspaceFetch(getSendPlaygroundChatUrl(), {
    ...options,
    method: "POST",
    headers,
    body: JSON.stringify(body),
    signal,
  });
  const id = res.headers.get("x-playground-chat");
  if (id) accepted(id);
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    if (res.status === 401 && !id) location.replace("/");
    throw new Error(
      messageProblem(data) || "Request failed (HTTP " + res.status + ").",
    );
  }
  if (res.headers.get("content-type")?.startsWith("text/event-stream")) {
    await consume(res, update);
    return;
  }
  return (await res.json()) as Payload;
}
