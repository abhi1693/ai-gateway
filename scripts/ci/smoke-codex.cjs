// Exercise the shipped Codex config and ephemeral chat lifecycle offline.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { once } = require("node:events");
const { spawn } = require("node:child_process");

const pause = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));
const version = process.argv[2];
const home = "/var/lib/codex";
const runtime = "/var/lib/codex-runtime";
const clients = new Set();
const children = new Set();
const deadline = setTimeout(() => {
  console.error("Codex native contracts exceeded 55 seconds");
  process.exit(1);
}, 55_000);

function track(child) {
  children.add(child);
  child.output = "";
  for (const stream of [child.stdout, child.stderr]) {
    stream.on("data", (data) => {
      child.output = (child.output + data).slice(-8000);
    });
  }
  return child;
}

async function stop(child) {
  if (child?.exitCode !== null || child?.signalCode !== null) return;
  child.kill("SIGTERM");
  await Promise.race([once(child, "exit"), pause(2000)]);
  if (child.exitCode === null) child.kill("SIGKILL");
}

async function eventually(check, message, milliseconds = 5000) {
  const end = Date.now() + milliseconds;
  do {
    if (await check()) return;
    await pause(50);
  } while (Date.now() < end);
  assert.fail(message);
}

async function connection() {
  let socket;
  await eventually(
    async () => {
      socket = new WebSocket("ws://127.0.0.1:4500");
      return new Promise((resolve) => {
        socket.addEventListener("open", () => resolve(true), { once: true });
        socket.addEventListener("error", () => resolve(false), { once: true });
      });
    },
    "Codex app-server did not listen",
    10_000,
  );
  let identifier = 1;
  const pending = new Map();
  const notifications = [];
  socket.addEventListener("message", ({ data }) => {
    const message = JSON.parse(data);
    if (message.method) notifications.push(message);
    const request = pending.get(message.id);
    if (!request) return;
    clearTimeout(request.timeout);
    pending.delete(message.id);
    if (message.error) request.reject(new Error(`Codex RPC ${request.method} failed`));
    else request.resolve(message.result);
  });
  const client = {
    notifications,
    async request(method, params = {}) {
      const id = identifier++;
      return new Promise((resolve, reject) => {
        const timeout = setTimeout(() => {
          pending.delete(id);
          reject(new Error(`Codex RPC ${method} timed out`));
        }, 5000);
        pending.set(id, { resolve, reject, timeout, method });
        socket.send(JSON.stringify({ id, method, params }));
      });
    },
    async close() {
      clients.delete(client);
      socket.close();
      await Promise.race([once(socket, "close"), pause(500)]);
      for (const request of pending.values()) clearTimeout(request.timeout);
      pending.clear();
    },
  };
  clients.add(client);
  await client.request("initialize", {
    clientInfo: { name: "router-native-ci", version },
    capabilities: { experimentalApi: true },
  });
  socket.send(JSON.stringify({ method: "initialized", params: {} }));
  return client;
}

async function main() {
  assert.equal(process.getuid(), 10001);
  assert.equal(process.getgid(), 10001);
  assert.equal(process.env.CODEX_HOME, home, "Native fixture CODEX_HOME must match the container");
  assert.equal(
    process.env.CODEX_SQLITE_HOME,
    runtime,
    "Native fixture SQLite home must match the container",
  );
  assert.throws(() => fs.writeFileSync("/opt/codex/smoke-must-not-write", "x"), {
    code: "EROFS",
  });
  let responseStream;
  let modelRequests = 0;
  const sendEvent = (event) =>
    responseStream.write(`event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`);
  const completeModelResponse = () => {
    sendEvent({
      type: "response.output_item.done",
      item: {
        type: "message",
        role: "assistant",
        id: "native-fixture-message",
        content: [{ type: "output_text", text: "Done" }],
      },
    });
    sendEvent({
      type: "response.completed",
      response: {
        id: "native-fixture-response",
        usage: { input_tokens: 0, output_tokens: 0, total_tokens: 0 },
      },
    });
    responseStream.end();
  };
  const model = http.createServer((request, response) => {
    request.resume();
    if (request.method === "POST" && request.url === "/v1/responses") {
      modelRequests++;
      responseStream = response;
      response.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" });
      sendEvent({ type: "response.created", response: { id: "native-fixture-response" } });
    } else if (request.url === "/v1/models") {
      response.writeHead(200, { "Content-Type": "application/json" });
      response.end('{"object":"list","data":[]}');
    } else {
      response.writeHead(426);
      response.end();
    }
  });
  model.listen(0, "127.0.0.1");
  await once(model, "listening");
  try {
    fs.copyFileSync("/opt/codex/config.toml", path.join(home,"config.toml"));
    fs.chmodSync(path.join(home,"config.toml"), 0o600);
    const server = track(
      spawn(
        "/usr/local/bin/codex",
        [
          "app-server",
          "--listen",
          "ws://127.0.0.1:4500",
          "-c",
          'history.persistence="none"',
          "-c",
          'model="mock-model"',
          "-c",
          'model_provider="native_smoke"',
          "-c",
          'model_providers.native_smoke.name="Isolated native smoke"',
          "-c",
          `model_providers.native_smoke.base_url="http://127.0.0.1:${model.address().port}/v1"`,
          "-c",
          'model_providers.native_smoke.wire_api="responses"',
          "-c",
          "model_providers.native_smoke.requires_openai_auth=false",
          "-c",
          "model_providers.native_smoke.supports_websockets=false",
          "-c",
          "model_providers.native_smoke.request_max_retries=0",
          "-c",
          "model_providers.native_smoke.stream_max_retries=0",
        ],
        {
          stdio: ["ignore", "pipe", "pipe"],
          env: {
            ...process.env,
            RUST_LOG: "warn",
          },
        },
      ),
    );
    try {
      const client = await connection();
      assert.equal(fs.statSync(path.join(home, "config.toml")).mode & 0o777, 0o600);
      const configuration = await client.request("config/read", { includeLayers: false });
      assert.equal(
        configuration.config.thread_unload_delay_secs,
        0,
        "Shipped idle cleanup is missing",
      );
      const account = await client.request("account/read", { refreshToken: false });
      assert.equal(typeof account.requiresOpenaiAuth, "boolean");
      assert.equal(account.account, null, "Native smoke must not have operator credentials");
      const startThread = async (owner) => {
        const profile = "router-native-smoke";
        const thread = await owner.request("thread/start", {
          model: "mock-model",
          ephemeral: true,
          approvalPolicy: "never",
          permissions: profile,
          config: {
            project_doc_max_bytes: 0,
            permissions: {
              [profile]: { filesystem: { "/": "deny" }, network: { enabled: false } },
            },
            features: { code_mode_host: false },
          },
        });
        assert.equal(thread.activePermissionProfile.id, profile);
        assert.equal(thread.activePermissionProfile.extends, null);
        return thread.thread.id;
      };
      const loaded = async (id) => (await client.request("thread/loaded/list")).data.includes(id);
      const idle = await startThread(client);
      assert.equal(await loaded(idle), true);
      assert.equal(
        (await client.request("thread/unsubscribe", { threadId: idle })).status,
        "unsubscribed",
      );
      await eventually(async () => !(await loaded(idle)), "Idle unsubscribed thread stayed loaded");

      const disconnected = await connection();
      const orphan = await startThread(disconnected);
      await disconnected.close();
      await eventually(
        async () => !(await loaded(orphan)),
        "Disconnected client's thread stayed loaded",
      );

      const active = await startThread(client);
      const turn = await client.request("turn/start", {
        threadId: active,
        input: [{ type: "text", text: "Return the disposable fixture answer" }],
      });
      assert.equal(turn.turn.status, "inProgress");
      await eventually(() => !!responseStream, "Mock model did not receive the active turn");
      assert.equal(
        (await client.request("thread/unsubscribe", { threadId: active })).status,
        "unsubscribed",
      );
      await pause(1250);
      assert.equal(await loaded(active), true, "Idle cleanup evicted an active turn");
      assert.equal(responseStream.destroyed, false, "Idle cleanup aborted the model stream");
      completeModelResponse();
      await eventually(
        async () => !(await loaded(active)),
        "Completed analysis thread stayed loaded",
      );
      // Independently prove the same mock stream finishes successfully. Keep this
      // thread subscribed so a malformed/error completion cannot pass as unloading.
      responseStream = undefined;
      const successful = await startThread(client);
      const successfulTurn = await client.request("turn/start", {
        threadId: successful,
        input: [{ type: "text", text: "Return the disposable fixture answer" }],
      });
      await eventually(() => !!responseStream, "Mock model did not receive the successful turn");
      completeModelResponse();
      const completion = () =>
        client.notifications.find(
          (message) =>
            message.method === "turn/completed" &&
            message.params.threadId === successful &&
            message.params.turn.id === successfulTurn.turn.id,
        );
      await eventually(() => !!completion(), "Subscribed turn did not report completion");
      assert.equal(completion().params.turn.status, "completed", "Mock turn failed");
      const output = client.notifications.find(
        (message) =>
          message.method === "item/completed" &&
          message.params.threadId === successful &&
          message.params.turnId === successfulTurn.turn.id &&
          message.params.item.type === "agentMessage",
      );
      assert.equal(output?.params.item.text, "Done", "Mock assistant output was not delivered");
      assert.equal(await loaded(successful), true);
      assert.equal(
        (await client.request("thread/unsubscribe", { threadId: successful })).status,
        "unsubscribed",
      );
      await eventually(
        async () => !(await loaded(successful)),
        "Successfully completed analysis thread stayed loaded",
      );
      assert.equal(modelRequests, 2);
      server.output = ""; // Isolate chat diagnostics from the native workspace tests.
      const chat = track(spawn("/opt/codex/.venv/bin/python", ["/opt/router-smoke/codex-chat-smoke.py"], {
        env: {
          ...process.env,
          PYTHONPATH: ["/opt/codex", process.env.PYTHONPATH].filter(Boolean).join(":"),
        },
        stdio: ["ignore", "pipe", "pipe"],
      }));
      const finished = once(chat, "exit");
      for (const expected of [3, 4]) {
        await eventually(() => chat.exitCode !== null || modelRequests === expected, "Chat request missing", 12000);
        assert.equal(chat.exitCode, null, chat.output);
        const item = {
          id: "search-" + expected,
          type: "web_search_call",
          status: "completed",
          action: { type: "search", query: "synthetic query" },
        };
        sendEvent({ type: "response.output_item.added", item: { ...item, status: "in_progress" } });
        sendEvent({ type: "response.output_item.done", item });
        completeModelResponse();
      }
      assert.equal((await finished)[0], 0, chat.output);
      assert.doesNotMatch(server.output, /failed to stat repo skills root/);
      console.log("Codex through Chat Completions and SSE passed");
      console.log(
        "Shipped CLI/config, idle/disconnect cleanup, successful output and active-turn safety passed",
      );
    } catch (error) {
      console.error(server.output);
      throw error;
    } finally {
      await stop(server);
    }
  } finally {
    responseStream?.destroy();
    model.closeAllConnections();
    await new Promise((resolve) => model.close(resolve));
  }
}

main()
  .catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
  })
  .finally(async () => {
    for (const client of clients) await client.close();
    await Promise.all([...children].map(stop));
    clearTimeout(deadline);
  });
