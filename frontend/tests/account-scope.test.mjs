import assert from "node:assert/strict";
import test from "node:test";
import { owner, organization, tab } from "./request-tab.mjs";
import { resolveSourceImports } from "./source-imports.mjs";

const hooks = resolveSourceImports();
const { request } = await import("../src/lib/api/request.ts");
const { accountId } = await import("../src/lib/navigation.ts");
const { accountHref, invitationId } =
  await import("../src/lib/account-scope.ts");
hooks.deregister();

test("invitation links retain the organization in the path", (t) => {
  tab(t, () => assert.fail("Browsing a link should not make a request"));
  const team = "1".repeat(32);
  const invitation = "2".repeat(32);
  assert.equal(accountHref(team), "/o/" + team + "/workspaces");
  location.pathname = accountHref(team, "/members");
  location.search = "?invitation=" + invitation;
  assert.equal(location.pathname, "/o/" + team + "/members");
  assert.equal(invitationId(), invitation);
  assert.equal(accountId(), team);
  location.search = "?invitation=invalid";
  assert.equal(invitationId(), undefined);
  assert.equal(accountId(), team);
});

test("page paths determine scope even with conflicting storage and query values", async (t) => {
  const other = "2".repeat(32);
  const sent = [];
  const redirects = tab(t, async (path, { headers }) => {
    sent.push([headers.get("x-workspace-id"), headers.get("x-account-id")]);
    return path === "/api/account"
      ? Response.json({ detail: "Not found" }, { status: 404 })
      : Response.json([]);
  });
  sessionStorage.setItem("ai-gateway-account", other);
  location.search = "?account=" + other;
  await request("/api/workspace/models");
  await request("/api/account/tokens");
  location.pathname = accountHref(other);
  await request("/api/account/costs?period=month");
  await request("/api/accounts");
  await assert.rejects(request("/api/account"), { status: 404 });
  assert.deepEqual(sent, [
    [owner, organization],
    [owner, organization],
    [null, other],
    [null, null],
    [null, other],
  ]);
  assert.deepEqual(redirects, ["/"]);
});

test("a lost last membership returns to onboarding without selecting another organization", async (t) => {
  const redirects = tab(t, async () =>
    Response.json(
      { detail: "An organization is required." },
      {
        status: 403,
        headers: { "X-Organization-Required": "true" },
      },
    ),
  );
  location.pathname = accountHref(organization);
  await assert.rejects(request("/api/account"), { status: 403 });
  assert.deepEqual(redirects, ["/onboarding"]);
});

test("an ordinary permission error keeps the account selected for retry", async (t) => {
  const redirects = tab(t, async () =>
    Response.json({ detail: "Access expired" }, { status: 403 }),
  );
  const selected = "1".repeat(32);
  location.pathname = accountHref(selected);
  await assert.rejects(request("/api/account"), { status: 403 });
  assert.equal(accountId(), selected);
  assert.deepEqual(redirects, []);
});
