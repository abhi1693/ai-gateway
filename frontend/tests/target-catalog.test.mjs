import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { token, workspace } from "./app-data.ts";
import { target } from "./playground-data.ts";
import { resolveSourceImports } from "./source-imports.mjs";

const hooks = resolveSourceImports();
const { useTargetCatalog, availableTokens, problem } =
  await import("../src/features/playground/inference.ts");
const { getListPlaygroundTargetsQueryKey } =
  await import("../src/lib/api/generated.ts");
const { ApiError } = await import("../src/lib/api/request.ts");
hooks.deregister();

function Catalog({ data, id, mode, source }) {
  const result = useTargetCatalog({ data }, id, mode, source);
  if (!result.isEnabled) return "Select an active token";
  return result.data?.map((row) => row.id).join(", ") ?? "Loading";
}

test("a warm model catalog is isolated across workspace, revision, credential, provider and output changes", () => {
  const cache = new QueryClient();
  const data = workspace();
  const first = token();
  const second = token({ id: "studio", status: "pending" });
  data.tokens = [first, second];
  const choice = { data, id: first.id, source: "personal", mode: "image" };
  const params = {
    revision: data.revision,
    token_id: first.id,
    source: choice.source,
    image: true,
  };
  cache.setQueryData(
    [...getListPlaygroundTargetsQueryKey(params), data.owner],
    [target],
  );
  function render(overrides = {}) {
    return renderToStaticMarkup(
      createElement(
        QueryClientProvider,
        { client: cache },
        createElement(Catalog, { ...choice, ...overrides }),
      ),
    );
  }
  try {
    assert.equal(render(), target.id);
    assert.equal(
      render({ data: { ...data, owner: "b".repeat(32) } }),
      "Loading",
    );
    assert.equal(
      render({ data: { ...data, revision: data.revision + 1 } }),
      "Loading",
    );
    assert.equal(render({ id: second.id }), "Loading");
    assert.equal(render({ id: "removed" }), "Select an active token");
    assert.equal(render({ source: undefined }), "Loading");
    assert.equal(render({ source: "team" }), "Loading");
    for (const mode of ["video", "speech", "transcription", "text"]) {
      assert.equal(render({ mode }), "Loading", mode);
    }
    assert.equal(render(), target.id);
  } finally {
    cache.clear();
  }
});

test("credential selection drops paused accounts and tokens expiring this second", (t) => {
  const now = 1700000000;
  t.mock.timers.enable({ apis: ["Date"], now: now * 1000 });
  const active = token({ policy: { expires: now + 1 } });
  const pending = token({ id: "pending", status: "pending" });
  const tokens = [
    active,
    pending,
    token({ id: "paused", status: "paused" }),
    token({ id: "expired", policy: { expires: now } }),
    token({ id: "over", status: "budget_blocked" }),
  ];
  assert.deepEqual(availableTokens(tokens), [active, pending]);
  t.mock.timers.tick(1000);
  assert.deepEqual(availableTokens(tokens), [pending]);
});

test("catalog errors show the API explanation and keep raw network failures private", () => {
  assert.equal(
    problem(new ApiError(403, "Token permission revoked")),
    "Token permission revoked",
  );
  assert.equal(
    problem(new TypeError("Cannot fetch internal address")),
    "Could not reach AI Gateway. Try again.",
  );
});
