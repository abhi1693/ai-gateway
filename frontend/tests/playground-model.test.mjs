import assert from "node:assert/strict";
import test from "node:test";
import { chat, chatId } from "./playground-data.ts";
import { resolveSourceImports } from "./source-imports.mjs";

const hooks = resolveSourceImports();
const {
  line,
  toLines,
  buildRequest,
  defaults,
  responseLine,
  resultLines,
  savedOptions,
  regenerate,
  displayJSON,
  messageProblem,
  chatURL,
} = await import("../src/features/playground/model.ts");
hooks.deregister();

test("an incomplete Responses event cannot prevent a later valid message from being displayed", () => {
  const data = {
    output: [
      null,
      { type: "reasoning" },
      { type: "message", content: null },
      {
        type: "message",
        content: [
          null,
          { type: "output_text", text: "First" },
          { refusal: "Second" },
        ],
      },
    ],
  };
  assert.equal(responseLine(data, "test").text, "First\nSecond");
  assert.equal(
    responseLine(
      { output: [null, { type: "message", content: [{}, null] }] },
      "test",
    ),
    undefined,
  );
});
test("untrusted attachment metadata never becomes a React child or hides the rest of a transcript", () => {
  const items = toLines(
    [
      {
        role: "user",
        attachments: [
          null,
          { purpose: "reference", filename: { name: "data" } },
          { filename: "doc.txt", bytes: 5 },
        ],
      },
    ],
    true,
  );
  assert.deepEqual(
    items.map((item) => item.attachments),
    [["Reference 2", "doc.txt · 5 B"]],
  );
});

test("drafts keep multipart order and message names while filtering invalid parts and unsupported roles", () => {
  const file = { type: "file", file: { filename: "a.txt", file_data: "QQ==" } };
  const pre = { type: "text", text: "Before" },
    post = { type: "text", text: "After" };
  const messages = [
    null,
    { role: "tool", content: "ignore" },
    { role: "developer", content: "Read" },
    {
      role: "user",
      name: "Dana",
      content: [
        pre,
        null,
        file,
        { type: "file", file: { filename: {} } },
        post,
      ],
    },
  ];
  const draft = toLines(messages);
  assert.equal(draft[1].text, "Before\nAfter");
  assert.deepEqual(draft[1].parts, [file]);
  assert.deepEqual(buildRequest("  draft ", draft, defaults, false), {
    model: "draft",
    messages: [
      messages[2],
      { role: "user", name: "Dana", content: [pre, file, post] },
    ],
  });
  assert.deepEqual(toLines(null), []);
  assert.deepEqual(toLines(messages, true), []);
  const fileOnly = line("user", "", [file]);
  assert.deepEqual(buildRequest("chat", [fileOnly], defaults, false).messages, [
    { role: "user", content: [file] },
  ]);
});

test("history shows attachment metadata without rendering raw files or hidden roles", () => {
  const history = toLines(
    [
      { role: "system", content: "internal" },
      {
        role: "user",
        content: "Edit",
        attachments: [
          {
            purpose: "source",
            filename: "first.png",
            bytes: 1024,
            file_data: "raw",
          },
          { purpose: "reference", filename: "other.png", bytes: 320 },
          { purpose: "mask", filename: "mask.png", preserve_unmasked: true },
        ],
      },
      { role: "assistant", content: "" },
      {
        role: "user",
        attachments: [{ purpose: "reference", filename: "file.webp" }],
      },
      { role: "user", attachments: [null, {}] },
    ],
    true,
  );
  assert.equal(history.length, 2);
  assert.deepEqual(history[0].attachments, [
    "Source · first.png · 1 KiB",
    "Reference 1 · other.png · 320 B",
    "Edit mask · mask.png · Unmasked pixels preserved",
  ]);
  assert.deepEqual(history[1].attachments, ["Reference 1 · file.webp"]);
  assert.equal(chatURL(chatId), "/playground?chat=" + chatId);
  assert.equal(chatURL(chatId, 2), "/playground?chat=" + chatId + "&turn=2");
});

test("search citations use Unicode code points, preserve source order and stay out of follow-up requests", () => {
  const citation = (end_index, url) => ({ url_citation: { end_index, url } });
  const text = "🪐A";
  const message = {
    content: text,
    annotations: [
      null,
      citation(0, "https://out.invalid"),
      citation(3, "https://out.invalid"),
      citation(1.5, "https://invalid.invalid"),
      citation(1, 42),
      citation(1, "invalid"),
      citation(1, "ftp://invalid.test/"),
      citation(1, "https://person:pass@example.org"),
      citation(1, "https://one.test/(abc)"),
      citation(1, "https://two.test"),
      citation(2, "http://three.test/path"),
    ],
  };
  const response = {
    web_search_provider: "openai",
    model: "astro",
    choices: [{ message }],
  };
  const answer = responseLine(response, "abc");
  assert.equal(
    answer.citedText,
    "🪐 [one.test](https://one.test/%28abc%29) [two.test](https://two.test/)A [three.test](http://three.test/path)",
  );
  assert.deepEqual(buildRequest("chat", [answer], defaults, false).messages, [
    { role: "assistant", content: text },
  ]);
  assert.equal(
    responseLine({ ...response, web_search_provider: "searxng" }, "abc")
      .citedText,
    undefined,
  );
});

test("interrupted answers stay visible but are not part of the next request", () => {
  const failed = chat({ status: "interrupted" });
  const messages = resultLines(failed);
  assert.equal(messages.at(-1).partial, true);
  assert.equal(messages.at(-1).text, "Summary complete");
  assert.deepEqual(
    buildRequest("again", messages, defaults, false).messages,
    failed.request.messages,
  );
  assert.equal(resultLines(chat()).at(-1).partial, false);
  const prompt = { role: "user", content: "Question" };
  const turn = chat({ request: { input: [prompt] }, response: null });
  assert.equal(resultLines(turn).length, 1);
  assert.equal(responseLine({ choices: [] }, "empty"), undefined);
  const read = (message) => responseLine({ choices: [{ message }] }, "visible");
  assert.equal(read({ audio: { transcript: "Spoken" } }).text, "Spoken");
  assert.equal(read({ refusal: "Not permitted" }).text, "Not permitted");
  assert.equal(
    read({ audio: { format: "mp3", data: "QQ==" } }).files[0].ext,
    "mp3",
  );
});

test("saved Responses settings restore a schema and numeric zero, while saved image options omit the old mask", () => {
  const schema = { type: "string" };
  const previous = savedOptions({
    input: [],
    background: true,
    max_output_tokens: 24,
    temperature: 0,
    top_p: "0.8",
    reasoning: { effort: "high" },
    text: { format: { schema } },
  });
  assert.equal(previous.responses, true);
  assert.equal(previous.background, true);
  assert.equal(previous.tokens, "24");
  assert.equal(previous.temperature, "0");
  assert.equal(previous.topP, "0.8");
  assert.equal(previous.effort, "high");
  assert.deepEqual(JSON.parse(previous.schema), schema);
  assert.equal(savedOptions({ input: [] }).schema, null);
  const restored = savedOptions({
    modalities: ["text", "image"],
    image: {
      action: "edit",
      mask: "private",
      preserve_unmasked: true,
      quality: "high",
    },
    max_tokens: 512,
    stop: ["end"],
  });
  assert.equal(restored.output, "image");
  assert.deepEqual(restored.image, { quality: "high" });
  assert.deepEqual(JSON.parse(restored.extra), { stop: ["end"] });
  assert.equal(restored.tokens, "512");
  assert.equal(savedOptions({ output_file: { format: "pdf" } }).output, "pdf");
  assert.equal(
    savedOptions({ audio: { format: "wav", voice: "echo" } }).voice,
    "echo",
  );
  assert.equal(savedOptions({}).output, "auto");
});

test("advanced options preserve supported fields but cannot silently replace the model or invalid JSON", () => {
  const input = [line("user", "Hello")];
  const request = (extra, fields = {}) =>
    buildRequest("main", input, { ...defaults, extra, ...fields }, true);
  assert.throws(() => request("{"), /Check the advanced/);
  for (const extra of ["null", "false", "[]"])
    assert.throws(() => request(extra), /Enter an object/);
  assert.throws(
    () => request('{"model":"other"}'),
    /Unsupported advanced field: model/,
  );
  const controls = {
    temperature: "0",
    seed: "0",
    topP: "0",
    tokens: "32",
    task: "  draft ",
    routing: " fast ",
    search: true,
    searchEngine: "searxng",
    effort: "high",
  };
  const built = request('{"frequency_penalty":0}', controls);
  assert.deepEqual(built, {
    model: "main",
    messages: [{ role: "user", content: "Hello" }],
    temperature: 0,
    seed: 0,
    top_p: 0,
    max_completion_tokens: 32,
    task_id: "draft",
    routing_task: "fast",
    web_search_options: { provider: "searxng" },
    stream: true,
    stream_options: { include_usage: true },
    frequency_penalty: 0,
    reasoning_effort: "high",
  });
  const restored = savedOptions(built);
  assert.equal(restored.searchEngine, "searxng");
  assert.deepEqual(request("", { search: true }).web_search_options, {});
});

test("regeneration preserves original content, image edit constraints and output file settings", () => {
  const before = {
    model: "first",
    messages: [{ role: "user", content: "original" }],
    image: {
      action: "edit",
      mask: "alpha",
      preserve_unmasked: true,
      quality: "low",
    },
    output_file: { format: "png" },
  };
  const after = { model: "second", messages: [], image: { quality: "high" } };
  assert.deepEqual(regenerate(before, after, false), {
    ...before,
    model: "second",
  });
  assert.deepEqual(regenerate(before, after, true), {
    ...before,
    model: "second",
    image: { ...before.image, quality: "high" },
  });
  assert.deepEqual(
    regenerate(
      { input: before.messages },
      { model: "new", input: [], background: true },
      true,
    ),
    { model: "new", input: before.messages, background: true },
  );
});

test("diagnostic JSON hides inline files but retains ordinary text and actionable cost errors", () => {
  const view = JSON.parse(
    displayJSON({
      file_data: "abc",
      link: "data:text/plain,hidden",
      binary: { b64_json: "raw", data: "original", mask: "actual" },
      model: "chat",
    }),
  );
  assert.equal(view.model, "chat");
  for (const value of [
    view.link,
    view.file_data,
    ...Object.values(view.binary),
  ])
    assert.match(value, /^\[inline file · \d+ characters\]$/);
  assert.match(
    messageProblem({ error: { code: "cost_unbounded" } }),
    /maximum cost is unknown/,
  );
  assert.equal(
    messageProblem({
      error: {
        code: "cost_unbounded",
        cost_reason: "unpriced",
        message: "Specific",
      },
    }),
    "Specific",
  );
  for (const data of [
    { detail: "Problem" },
    { error: { message: "Problem" } },
    { message: "Problem" },
    { error: { code: "Problem" } },
    { error: "Problem" },
  ])
    assert.equal(messageProblem(data), "Problem");
  assert.equal(messageProblem(null), "");
});
