import assert from "node:assert/strict";
import test from "node:test";
import { resolveSourceImports } from "./source-imports.mjs";
import { capabilities, chat, variant, targetName } from "./playground-data.ts";

const hooks = resolveSourceImports();
const { outgoing, canStream, repeatsTurn } =
  await import("../src/features/playground/request.ts");
const { defaults, line } = await import("../src/features/playground/model.ts");
hooks.deregister();

function compose(
  settings = {},
  { raw = null, context = [], profile = capabilities(), inputs = {} } = {},
) {
  return outgoing(
    {
      target: targetName,
      ready: !!profile,
      variants: profile?.variants ?? [],
      capabilities: profile,
    },
    context,
    "Hello",
    { ...defaults, stream: false, ...settings },
    { settings: {}, parts: [], ...inputs },
    raw,
  );
}

test("raw requests must belong to the selected target and supply messages", () => {
  const submit = (raw) => compose({}, { raw });
  assert.match(submit("invalid").issue, /valid Chat Completions JSON/);
  for (const raw of ["null", "true", "{}", '{"messages":[]}'])
    assert.match(submit(raw).issue, /nonempty messages/);
  const messages = [{ role: "user", content: "Raw test" }];
  assert.match(
    submit(JSON.stringify({ messages, model: "unrelated" })).issue,
    /selected target/,
  );
  assert.match(
    submit(JSON.stringify({ messages, provider: "main" })).issue,
    /target selector/,
  );
  assert.deepEqual(submit(JSON.stringify({ messages })), {
    issue: "",
    request: { model: targetName, messages },
  });
});

test("the editor enforces numeric ranges and preserves valid boundaries", () => {
  for (const [options, message] of [
    [{ tokens: "1.5" }, /output limit/],
    [{ tokens: "0" }, /output limit/],
    [{ tokens: "2049" }, /output limit/],
    [{ seed: "0.5" }, /Seed/],
    [{ temperature: "-1" }, /Temperature/],
    [{ temperature: "2.1" }, /Temperature/],
    [{ topP: "1.1" }, /Top P/],
    [{ topP: "-0.1" }, /Top P/],
    [{ stream: true, extra: '{"include_input":true}' }, /Turn off streaming/],
  ])
    assert.match(compose(options).issue, message);
  for (const temperature of ["0", "2"]) {
    const { request, issue } = compose({
      temperature,
      topP: "1",
      tokens: "2048",
    });
    assert.equal(issue, "");
    assert.equal(request.temperature, Number(temperature));
    assert.equal(request.max_completion_tokens, 2048);
  }
  assert.equal(compose({ tokens: "5" }, { profile: null }).issue, "");
});

test("a single alias variant must support all requested fields and the selected reasoning effort", () => {
  const limits = capabilities(
    variant({ parameters: ["temperature"] }),
    variant({ parameters: ["reasoning_effort"], reasoning_efforts: ["low"] }),
  );
  const profile = { profile: limits };
  assert.match(
    compose({ seed: "1" }, profile).issue,
    /Unsupported settings.*seed/,
  );
  assert.match(
    compose({ temperature: "0", effort: "low" }, profile).issue,
    /No single model/,
  );
  assert.match(
    compose({ effort: "high" }, profile).issue,
    /supported reasoning effort/,
  );
  assert.equal(compose({ effort: "low" }, profile).issue, "");
  const unbounded = variant({ parameters: ["reasoning_effort"] });
  assert.equal(
    compose({ effort: "high" }, { profile: capabilities(unbounded) }).issue,
    "",
  );
});

test("Responses mode strips chat-only settings and maps schema, sampling and background options", () => {
  const schema = {
    type: "object",
    properties: { title: { type: "string" } },
    required: ["title"],
  };
  const opts = {
    responses: true,
    schema: JSON.stringify(schema),
    background: true,
    stream: true,
    temperature: "0",
    topP: "0",
    tokens: "20",
    effort: "high",
    seed: "20",
    routing: "fast",
    task: "review",
    search: true,
    extra: '{"stop":["End"]}',
  };
  const profile = capabilities(
    variant({
      parameters: [
        "reasoning_effort",
        "response_format",
        "top_p",
        "temperature",
        "max_completion_tokens",
      ],
    }),
  );
  const { issue, request } = compose(opts, {
    profile,
    inputs: { useSearxng: true, settings: { audio: { format: "mp3" } } },
  });
  assert.equal(issue, "");
  assert.deepEqual(request, {
    model: targetName,
    input: [{ role: "user", content: "Hello" }],
    background: true,
    temperature: 0,
    top_p: 0,
    max_output_tokens: 20,
    reasoning: { effort: "high" },
    text: {
      format: { type: "json_schema", name: "answer", schema, strict: true },
    },
  });
  assert.deepEqual(compose({ responses: true }).request, {
    model: targetName,
    input: request.input,
  });
  assert.equal(compose({ responses: true, stream: true }).request.stream, true);
  assert.match(compose({ responses: true, schema: "{" }).issue, /valid JSON/);
  for (const schema of ["[]", "false", "null"])
    assert.match(
      compose({ responses: true, schema }).issue,
      /JSON schema object/,
    );
  assert.match(
    compose({ responses: true, schema: "{}" }).issue,
    /response_format/,
  );
  for (const context of [
    [{ ...line("user", "Hi"), name: "A" }],
    [line("user", "", [{ type: "image_url" }])],
  ]) {
    assert.match(
      compose({ responses: true }, { context }).issue,
      /supports text messages/,
    );
  }
});

test("media requests stay buffered and single-prompt constraints apply to the whole conversation", () => {
  const profile = capabilities(variant({ parameters: ["web_search_options"] }));
  assert.equal(canStream(defaults, { ready: false }), true);
  assert.equal(
    canStream(defaults, { ready: true, variants: profile.variants }),
    false,
  );
  const { request, issue } = compose(
    { output: "image", stream: true },
    {
      profile,
      inputs: {
        useSearxng: true,
        settings: { image: { quality: "high" }, modalities: ["image"] },
      },
    },
  );
  assert.equal(issue, "");
  assert.equal(Object.hasOwn(request, "stream"), false);
  assert.deepEqual(request.web_search_options, { provider: "searxng" });
  assert.deepEqual(request.image, { quality: "high" });
  assert.match(
    compose(
      {},
      {
        inputs: { requiresPrompt: true },
        context: [line("assistant", "Previous answer")],
      },
    ).issue,
    /takes one prompt/,
  );
});

test("a repeated send is distinct from a follow-up with a new prompt, name or controls", () => {
  const saved = chat();
  const previous = saved.request.messages[0];
  const follow = {
    ...saved.request,
    messages: [previous, { role: "assistant", content: "Answer" }, previous],
  };
  assert.equal(repeatsTurn(saved, follow), true);
  assert.equal(repeatsTurn(saved, { ...follow, temperature: 0 }), false);
  assert.equal(repeatsTurn(saved, { ...follow, model: "other" }), false);
  assert.equal(
    repeatsTurn(saved, {
      ...follow,
      messages: [previous, {}, line("user", "Different")],
    }),
    false,
  );
  assert.equal(repeatsTurn(saved, saved.request), false);
  assert.equal(repeatsTurn(saved, { input: [] }), false);
  const turn = (request) => chat({ request });
  assert.equal(repeatsTurn(turn({ input: [] }), follow), false);
  for (const change of [{ role: "assistant" }, { name: "Sam" }]) {
    assert.equal(
      repeatsTurn(turn({ messages: [{ ...previous, ...change }] }), follow),
      false,
    );
  }
  const file = { role: "user", content: [{ type: "file" }] };
  assert.equal(
    repeatsTurn(turn({ messages: [file] }), { messages: [file, {}, file] }),
    false,
  );
});
