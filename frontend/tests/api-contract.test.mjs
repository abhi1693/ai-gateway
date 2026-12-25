import assert from "node:assert/strict";
import test from "node:test";
import { build } from "esbuild";

const compiled = await build({
  entryPoints: [new URL("../src/lib/api/request.ts", import.meta.url).pathname],
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const { ApiError, request } = await import(
  `data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].contents).toString("base64")}`
);

test("generated error details remain available through the shared mutator", async () => {
  const location = globalThis.location;
  const fetch = globalThis.fetch;
  globalThis.location = { origin: "https://gateway.test" };
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ detail: "Invalid input" }), {
      status: 422,
      headers: { "content-type": "application/json" },
    });
  try {
    await assert.rejects(request("/api/account"), (error) => {
      assert(error instanceof ApiError);
      assert.equal(error.status, 422);
      assert.equal(error.detail, "Invalid input");
      return true;
    });
  } finally {
    globalThis.location = location;
    globalThis.fetch = fetch;
  }
});
