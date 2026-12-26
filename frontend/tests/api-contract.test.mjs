import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import test from "node:test";

const source = new URL("../src/lib/", import.meta.url);
const hooks = registerHooks({
  resolve(specifier, context, next) {
    if (
      context.parentURL?.startsWith(source.href) &&
      specifier === "../navigation"
    ) {
      return next(specifier + ".ts", context);
    }
    return next(specifier, context);
  },
});
const { ApiError, request, workspaceFetch } =
  await import("../src/lib/api/request.ts");
hooks.deregister();

const owner = "a".repeat(32);

function tab(t, respond) {
  const initial = { location: globalThis.location, window: globalThis.window };
  const redirects = [];
  globalThis.location = {
    origin: "https://gateway.test",
    pathname: "/w/" + owner + "/jobs",
    replace: (target) => redirects.push(target),
  };
  globalThis.window = globalThis;
  t.mock.method(globalThis, "fetch", respond);
  t.after(() => Object.assign(globalThis, initial));
  return redirects;
}

test("generated error details remain available through the shared mutator", async (t) => {
  tab(t, async () =>
    Response.json({ detail: "Invalid input" }, { status: 422 }),
  );
  await assert.rejects(request("/api/account"), (error) => {
    assert(error instanceof ApiError);
    assert.equal(error.status, 422);
    assert.equal(error.detail, "Invalid input");
    return true;
  });
});

test("rejects unrelated origins, non-API paths and unscoped workspace calls before transmission", async (t) => {
  tab(t, () => assert.fail("Unexpected HTTP call"));
  for (const url of [
    "https://external.invalid/api/account",
    "/private",
    "//external.invalid/auth/logout",
  ]) {
    await assert.rejects(workspaceFetch(url), {
      status: 400,
      detail: "Invalid API path.",
    });
  }
  location.pathname = "/account/profile";
  await assert.rejects(workspaceFetch("/api/workspace/jobs"), {
    status: 400,
    detail: "Select a workspace to continue.",
  });
});

test("the shared transport handles binary, empty, nested and non-JSON responses", async (t) => {
  const redirects = tab(t, async () => replies.shift());
  const replies = [
    new Response("sound", { headers: { "Content-Type": "audio/wav" } }),
    new Response(null, { status: 204 }),
    new Response("text"),
    Response.json({ error: { message: "Try later" } }, { status: 429 }),
    new Response("private upstream text", { status: 500 }),
    Response.json({}, { status: 401 }),
  ];
  assert.equal(await (await request("/api/workspace/speech")).text(), "sound");
  assert.equal(await request("/auth/logout"), undefined);
  assert.equal(await request("/api/account"), undefined);
  await assert.rejects(request("/api/account"), {
    status: 429,
    detail: "Try later",
  });
  await assert.rejects(request("/api/account"), {
    status: 500,
    detail: "Request failed. Check the form and try again.",
  });
  await assert.rejects(request("/auth/accounts"), { status: 401 });
  assert.deepEqual(redirects, []);
});

test("a tab pins its first session and never returns another account's data", async (t) => {
  const calls = [];
  const replies = [
    Response.json({}),
    Response.json({ csrf_token: "one" }),
    Response.json({ jobs: [] }),
    Response.json({}),
    Response.json({ detail: "Sign in" }, { status: 401 }),
    Response.json({ detail: "Expired" }, { status: 401 }),
    Response.json({ csrf_token: "two" }),
  ];
  const redirects = tab(t, async (path, options) => {
    calls.push({ path, ...options });
    return replies.shift();
  });
  await request("/api/account");
  await request("/api/account");
  const url = "/api/workspace/jobs?limit=5";
  assert.deepEqual(
    await request(url, { headers: { "X-Workspace-ID": "wrong" } }),
    { jobs: [] },
  );
  const read = calls[2];
  assert.equal(read.path, url);
  assert.equal(read.credentials, "same-origin");
  assert.equal(read.cache, "no-store");
  assert.equal(read.headers.get("x-workspace-id"), owner);
  assert.equal(read.headers.get("x-csrf-token"), "one");
  await request("/api/workspace/jobs", {
    method: "POST",
    headers: { "X-CSRF-Token": "submitted" },
  });
  assert.equal(calls[3].headers.get("x-csrf-token"), "submitted");
  await assert.rejects(request("/auth/accounts"), { status: 401 });
  assert.deepEqual(redirects, []);
  await assert.rejects(request("/api/workspace"), { status: 401 });
  await assert.rejects(request("/api/account"), {
    status: 401,
    detail: "Sign-in changed.",
  });
  assert.deepEqual(redirects, ["/", "/"]);
});
