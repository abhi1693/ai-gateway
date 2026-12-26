import assert from "node:assert/strict";
import test from "node:test";
import { owner, tab } from "./request-tab.mjs";
import { resolveSourceImports } from "./source-imports.mjs";
import { submission, chatId } from "./playground-data.ts";

const hooks = resolveSourceImports();
const { send } = await import("../src/features/playground/transport.ts");
hooks.deregister();

const encoder = new TextEncoder();
const event = (data) => "data: " + JSON.stringify(data) + "\r\n\r\n";
const done = "data: [DONE]\n\n";
const headers = {
  "content-type": "text/event-stream; charset=utf-8",
  "x-playground-chat": chatId,
};
function channel(t, ...responses) {
  const requests = [],
    accepted = [],
    updates = [];
  const abort = new AbortController();
  const redirects = tab(t, async (path, init) => {
    requests.push({ path, ...init });
    return responses.shift();
  });
  const submit = (fields) =>
    send(
      submission(fields),
      { headers: { "X-CSRF-Token": "test-csrf" } },
      abort.signal,
      (id) => accepted.push(id),
      (text) => updates.push(text),
    );
  return { submit, requests, accepted, updates, redirects, abort };
}

test("streamed bytes can split a Unicode character, a field name and the completion marker", async (t) => {
  const raw =
    ": heartbeat\n\n" +
    event({
      choices: [
        { index: 1, delta: { content: "other" } },
        { index: 0, delta: { role: "assistant" } },
      ],
    }) +
    event({ choices: [{ index: 0, delta: { content: "A🟢" } }] }) +
    event({ choices: [{ index: 0, delta: { refusal: "B" } }] }) +
    event({ type: "response.created", response: { status: "in_progress" } }) +
    event({ type: "response.output_text.delta", delta: "C" }) +
    event({ type: "response.refusal.delta", delta: "D" }) +
    event({ choices: [], usage: { total_tokens: 4 } }) +
    done;
  const body = new ReadableStream({
    start(controller) {
      for (const byte of encoder.encode(raw))
        controller.enqueue(Uint8Array.of(byte));
      controller.close();
    },
  });
  const { submit, requests, accepted, updates, abort } = channel(
    t,
    new Response(body, { headers }),
  );
  assert.equal(await submit(), undefined);
  assert.deepEqual(accepted, [chatId]);
  assert.deepEqual(updates, ["A🟢", "A🟢B", "A🟢BC", "A🟢BCD"]);
  const [request] = requests;
  assert.equal(request.path, "/api/workspace/playground/chat");
  assert.equal(request.headers.get("X-Workspace-ID"), owner);
  assert.equal(request.headers.get("X-CSRF-Token"), "test-csrf");
  assert.equal(request.headers.get("Prefer"), "return=minimal");
  assert.equal(request.headers.get("Content-Type"), "application/json");
  assert.equal(request.credentials, "same-origin");
  assert.equal(request.method, "POST");
  assert.equal(request.signal, abort.signal);
  assert.deepEqual(JSON.parse(request.body), submission());
});

test("malformed deltas and broken events stop streaming without exposing their raw payload", async (t) => {
  const invalid = [
    event({
      type: "response.output_text.delta",
      delta: { invalid: "private" },
    }),
    event({ choices: [{ index: 0, delta: { content: 21 } }] }),
    "data: private output\n\n",
    event(null),
    event({ choices: [{ index: 0, delta: { content: 0 } }] }),
  ];
  const { submit, updates } = channel(
    t,
    ...invalid.map((raw) => new Response(raw + done, { headers })),
  );
  for (const _ of invalid)
    await assert.rejects(submit(), {
      message:
        "Could not read the response stream. Check the saved turn before retrying.",
    });
  assert.deepEqual(updates, []);
});

test("missing bodies, interrupted streams and in-band errors are never treated as completed answers", async (t) => {
  const { submit, updates } = channel(
    t,
    new Response(null, { headers }),
    new Response(
      event({ choices: [{ index: 0, delta: { content: "Partial" } }] }),
      { headers },
    ),
    new Response(event({ error: { message: "Failed at source" } }) + done, {
      headers,
    }),
    new Response(event({ error: {} }), { headers }),
  );
  await assert.rejects(submit(), /could not open the response stream/);
  await assert.rejects(submit(), /ended early.*saved turn/);
  assert.deepEqual(updates, ["Partial"]);
  await assert.rejects(submit(), /Failed at source/);
  await assert.rejects(submit(), /The stream ended early/);
});

test("validation keeps JSON and a gateway session expiry redirects only before a chat has been accepted", async (t) => {
  const { submit, requests, redirects, accepted } = channel(
    t,
    Response.json({ valid: true }),
    Response.json({ detail: "Session expired" }, { status: 401 }),
    Response.json(
      { error: { message: "Model unavailable" } },
      { status: 401, headers: { "x-playground-chat": chatId } },
    ),
    new Response("private error", { status: 503 }),
  );
  assert.deepEqual(await submit({ validate_only: true }), { valid: true });
  assert.equal(requests[0].headers.has("Prefer"), false);
  await assert.rejects(submit(), /Session expired/);
  await assert.rejects(submit(), /Model unavailable/);
  await assert.rejects(submit(), { message: "Request failed (HTTP 503)." });
  assert.deepEqual(redirects, ["/"]);
  assert.deepEqual(accepted, [chatId]);
});
