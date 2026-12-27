import assert from "node:assert/strict";
import test from "node:test";
import {
  organizationHref,
  localPage,
  navigationTarget,
  replacePage,
  scopedHref,
  visit,
  workspaceHref,
  workspaceId,
} from "../src/lib/navigation.ts";

const owner = "a".repeat(32);
const organization = "b".repeat(32);
const orgRoot = "/o/" + organization;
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
  assert.equal(
    workspaceHref(owner, "/overview", organization),
    orgRoot + "/w/" + owner + "/overview",
  );
});

test("navigation carries the tab workspace only to local workspace sections", (t) => {
  const root = orgRoot + "/w/" + owner;
  const navigations = tab(t, root + "/models/add");
  assert.equal(workspaceId(), owner);
  assert.equal(localPage(), "/models/add");
  visit("/logs?q=task#latest");
  assert.equal(navigationTarget(), root + "/logs");
  replacePage(organizationHref("/profile"));
  assert.equal(navigationTarget(), orgRoot + "/profile");
  visit("https://example.invalid/models");
  assert.equal(navigationTarget(), undefined);
  assert.deepEqual(navigations, [
    ["assign", root + "/logs?q=task#latest"],
    ["replace", orgRoot + "/profile"],
    ["assign", "https://example.invalid/models"],
  ]);
  for (const url of ["/models-other", "//example.invalid/logs", "/register"]) {
    assert.equal(scopedHref(url), url);
  }
});

test("account reporting links keep account scope and reject malformed tab ids", (t) => {
  tab(t, orgRoot + "/profile");
  for (const href of [
    "/logs/record",
    "/activity",
    "/budgets?show=all",
    "/caching#defaults",
  ]) {
    assert.equal(scopedHref(href), orgRoot + href);
  }
  assert.equal(scopedHref("/models"), orgRoot + "/models");
  location.pathname = orgRoot + "/w/" + owner + "b/overview";
  assert.equal(workspaceId(), undefined);
  assert.equal(scopedHref("/logs"), "/logs");
});

test("organization and workspace scope stay together when switching", (t) => {
  const org = "b".repeat(32);
  const root = "/o/" + org;
  tab(t, root + "/w/" + owner + "/tokens");
  assert.equal(scopedHref("/tokens/add"), root + "/w/" + owner + "/tokens/add");
  assert.equal(
    workspaceHref("c".repeat(32), "/models"),
    root + "/w/" + "c".repeat(32) + "/models",
  );
});
