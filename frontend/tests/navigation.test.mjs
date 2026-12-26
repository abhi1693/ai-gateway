import assert from "node:assert/strict";
import test from "node:test";
import {
  localPage,
  navigationTarget,
  replacePage,
  scopedHref,
  visit,
  workspaceHref,
  workspaceId,
} from "../src/lib/navigation.ts";

const owner = "a".repeat(32);
function tab(t, pathname) {
  const navigations = [];
  const origin = "https://gateway.invalid";
  globalThis.window = globalThis;
  globalThis.location = {
    pathname,
    origin,
    href: origin + pathname,
    assign: (url) => navigations.push(["assign", url]),
    replace: (url) => navigations.push(["replace", url]),
  };
  t.after(() => {
    delete globalThis.window;
    delete globalThis.location;
  });
  return navigations;
}

test("server rendering has no tab binding", () => {
  assert.equal(workspaceId(), undefined);
  assert.equal(scopedHref("/overview"), "/overview");
  assert.equal(workspaceHref(owner), "/w/" + owner + "/overview");
});

test("navigation carries the tab workspace only to local workspace sections", (t) => {
  const root = "/w/" + owner;
  const navigations = tab(t, root + "/models/add");
  assert.equal(workspaceId(), owner);
  assert.equal(localPage(), "/models/add");
  visit("/logs?q=task#latest");
  assert.equal(navigationTarget(), root + "/logs");
  replacePage("/account/profile");
  assert.equal(navigationTarget(), "/account/profile");
  visit("https://example.invalid/models");
  assert.equal(navigationTarget(), undefined);
  assert.deepEqual(navigations, [
    ["assign", root + "/logs?q=task#latest"],
    ["replace", "/account/profile"],
    ["assign", "https://example.invalid/models"],
  ]);
  for (const url of [
    "/models-other",
    "//example.invalid/logs",
    "/auth/login",
  ]) {
    assert.equal(scopedHref(url), url);
  }
});

test("account reporting links keep account scope and reject malformed tab ids", (t) => {
  tab(t, "/account/profile");
  for (const href of [
    "/logs/record",
    "/activity",
    "/budgets?show=all",
    "/caching#defaults",
  ]) {
    assert.equal(scopedHref(href), "/account" + href);
  }
  assert.equal(scopedHref("/models"), "/models");
  location.pathname = "/w/" + owner + "b/overview";
  assert.equal(workspaceId(), undefined);
  assert.equal(scopedHref("/logs"), "/logs");
});
